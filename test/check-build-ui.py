#!/usr/bin/env python3
"""Local TUI smoke check: python docs/check-build-ui.py (requires pi + tmux)."""
import json
import os
import re
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
import time

root = Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(prefix="pi-build-ui-") as tmp:
    socket = str(Path(tmp) / "tmux.sock")
    Path(tmp, "settings.json").write_text(json.dumps({"theme": "build"}))
    # WSL binds the native transcript search to Ctrl+F, which the selection search box also uses.
    Path(tmp, "keybindings.json").write_text(json.dumps({"tui.altScreen.search": "ctrl+shift+f"}))
    # Shadow wl-copy: test Pi's native clipboard API without touching the user's clipboard.
    clipboard = Path(tmp, "clipboard.txt")
    clipboard_fail = Path(tmp, "clipboard-fail")
    bin_dir = Path(tmp, "bin")
    bin_dir.mkdir()
    copier = bin_dir / "wl-copy"
    copier.write_text("#!/usr/bin/env python3\nimport os, sys\nfrom pathlib import Path\n"
                      "if Path(os.environ['COPY_FAIL']).exists(): sys.exit(1)\n"
                      "Path(os.environ['COPY_RECORD']).write_bytes(sys.stdin.buffer.read())\n")
    copier.chmod(0o755)
    # Pi falls back to the Windows clipboard over WSL interop, which would both write the real
    # clipboard and hide the injected failure; a failing wslpath stops that route before PowerShell.
    wslpath = bin_dir / "wslpath"
    wslpath.write_text("#!/bin/sh\nexit 1\n")
    wslpath.chmod(0o755)
    # Pi asks tmux for its keyboard options after startup and may append a warning to the
    # transcript; record each answered query so the check can wait for that point.
    tmux_queries = Path(tmp, "tmux-queries.log")
    tmux_shim = bin_dir / "tmux"
    tmux_shim.write_text(f"#!/bin/sh\n{shlex.quote(shutil.which('tmux'))} \"$@\"; status=$?\n"
                         f"[ \"$1\" = show ] && echo \"$*\" >> {shlex.quote(str(tmux_queries))}\nexit $status\n")
    tmux_shim.chmod(0o755)
    # The isolated server must not inherit the host tmux config; give it the setup Pi recommends.
    # -q: tmux before 3.5 has no extended-keys-format, and Pi then skips that check.
    tmux_conf = Path(tmp, "tmux.conf")
    tmux_conf.write_text("set -g extended-keys on\nset -gq extended-keys-format csi-u\n")

    def tmux(*args):
        return subprocess.check_output(["tmux", "-f", str(tmux_conf), "-S", socket, *args], text=True)

    def send(*keys):
        for key in keys:
            tmux("send-keys", "-t", "check", key)
            # Legacy terminals distinguish Escape from Alt+<next key> by a short timeout.
            if key == "Escape": time.sleep(.12)

    def send_together(*keys):
        # One send-keys call reaches pi as one input chunk: it handles every key before its next frame.
        tmux("send-keys", "-t", "check", *keys)

    def ensure_output(marker="OUTPUT"):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            screen = tmux("capture-pane", "-p", "-t", "check")
            if marker in screen:
                return screen
            time.sleep(0.05)
        send("M-o")
        return wait_for(marker)

    def wait_for(text, present=True):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            screen = tmux("capture-pane", "-p", "-t", "check")
            if (text in screen) == present:
                return screen
            time.sleep(0.05)
        raise AssertionError(f"Expected {text!r}, present={present}\n{screen}")

    def wait_file(name):
        deadline = time.monotonic() + 12
        while not Path(tmp, name).exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert Path(tmp, name).exists(), f"Fixture did not reach {name}"

    def reload_runtime():
        marker = Path(tmp, "runtime-ready")
        previous = marker.read_text()
        send("C-u", "/reload", "Enter")
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            if marker.read_text() != previous: return
            time.sleep(.05)
        raise AssertionError("Reload did not render the replacement runtime")

    # Persisted output blocks, including a sibling branch that must not appear.
    stamp = "2026-01-01T00:00:00.000Z"
    usage = dict(input=0, output=0, cacheRead=0, cacheWrite=0, totalTokens=0,
                 cost=dict(input=0, output=0, cacheRead=0, cacheWrite=0, total=0))
    def assistant(texts):
        return dict(role="assistant", content=[dict(type="text", text=t) for t in texts],
                    api="openai-completions", provider="openai", model="gpt-4o",
                    usage=usage, stopReason="stop", timestamp=1767225600000)
    entries = [dict(type="session", version=3, id="build-ui-test", timestamp=stamp, cwd=tmp)]
    for ident, parent, message in [
        ("answer", None, assistant(["FIRST_BLOCK 中文🙂", "SECOND_BLOCK\n```python\nprint('intact')\n```"])),
        ("sibling", "answer", assistant(["ABANDONED_BRANCH"])),
        ("tool", "answer", dict(role="toolResult", toolCallId="test-call", toolName="bash",
                               content=[dict(type="text", text="\n".join(f"TOOL_LINE_{i:03d}" for i in range(80)))],
                               isError=False, timestamp=1767225600000)),
    ]:
        entries.append(dict(type="message", id=ident, parentId=parent, timestamp=stamp, message=message))
    entries[1]["message"]["content"].append(dict(type="toolCall", id="test-call", name="bash", arguments={"command": "printf sample"}))
    # Truncated output keeps its complete text on disk; the reader can load it on demand.
    full_output = Path(tmp, "full-output.txt")
    wrap_line = "WRAP_BEGIN_" + "1234567890" * 6 + "中文🙂WRAP_END"
    full_output.write_text("\n".join(f"FULL_EXTRA_LINE_{i:02d}" for i in range(30)) + "\n" + wrap_line + "\n")
    entries[3]["message"]["details"] = dict(fullOutputPath=str(full_output))
    entries[1]["message"]["stopReason"] = "toolUse"
    session = Path(tmp, "sessions", "--" + tmp.lstrip("/").replace("/", "-") + "--", "sample.jsonl")
    session.parent.mkdir(parents=True)
    session.write_text("".join(json.dumps(e) + "\n" for e in entries))

    command = [
        "env", "-u", "HERDR_ENV", "-u", "HERDR_SOCKET_PATH", "-u", "HERDR_PANE_ID", "-u", "DISPLAY", "-u", "SSH_CONNECTION", "-u", "SSH_CLIENT", "-u", "MOSH_CONNECTION",
        f"PATH={bin_dir}:{os.environ['PATH']}", "WAYLAND_DISPLAY=pi-test",
        f"COPY_RECORD={clipboard}", f"COPY_FAIL={clipboard_fail}",
        f"PI_CODING_AGENT_DIR={tmp}", "PI_TELEMETRY=0", "pi", "--offline",
        "--session", str(session), "--no-extensions", "--no-skills", "--no-prompt-templates",
        "--no-context-files", "--no-themes", "--no-approve", "--model", "openai/gpt-4o",
        "--theme", str(root / "themes/build.json"), "--use-theme", "build",
        "-e", str(root / "extensions/build-ui.ts"),
    ]
    try:
        pointer_messages = [
            dict(role="user", content="DOUBLE_USER", timestamp=1767225600000),
            assistant(["# DOUBLE_HEADING\n\n**DOUBLE_BOLD** DOUBLE_ASSISTANT"]),
            dict(assistant([]), content=[dict(type="thinking", thinking="DOUBLE_THINKING"),
                                        dict(type="text", text="DOUBLE_AFTER_THINKING")]),
            dict(assistant([]), content=[dict(type="toolCall", id="double-tool", name="bash",
                                             arguments={"command": "printf DOUBLE_TOOL"})], stopReason="toolUse"),
            dict(role="toolResult", toolCallId="double-tool", toolName="bash",
                 content=[dict(type="text", text="DOUBLE_TOOL")], isError=False, timestamp=1767225600000),
        ]
        pointer_entries = [dict(type="session", version=3, id="double-click", timestamp=stamp, cwd=tmp)]
        for index, message in enumerate(pointer_messages):
            pointer_entries.append(dict(type="message", id=f"double-{index}",
                                        parentId=f"double-{index - 1}" if index else None,
                                        timestamp=stamp, message=message))
        pointer_entries.append(dict(type="custom_message", id="double-custom", parentId="double-4",
                                    timestamp=stamp, customType="double-test", content="**DOUBLE_CUSTOM**", display=True))
        session.write_text("".join(json.dumps(entry) + "\n" for entry in pointer_entries))
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "42", "-c", tmp, shlex.join(command))
        tmux("set-option", "-g", "exit-empty", "off")
        wait_for("DOUBLE_ASSISTANT")
        deadline = time.monotonic() + 12
        while len(tmux_queries.read_text().splitlines() if tmux_queries.exists() else []) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        assert tmux_queries.exists() and len(tmux_queries.read_text().splitlines()) == 2, "Pi did not query tmux keyboard setup"
        send("Escape")
        # A warning would shift every later layout assertion whenever it happened to land.
        assert "tmux extended-keys" not in wait_for("OUTPUT", False), "Isolated tmux must use Pi's keyboard setup"
        send("!printf DOUBLE_SHELL", "Enter")
        wait_for("DOUBLE_SHELL")
        send("DOUBLE_DRAFT")
        wait_for("DOUBLE_DRAFT")

        def pointer_click(marker, twice=True):
            frame = wait_for(marker)
            row, line = next((row, line) for row, line in enumerate(frame.splitlines()) if marker in line)
            column = line.index(marker) + 2
            for _ in range(2 if twice else 1):
                for phase in ("M", "m"):
                    tmux("send-keys", "-t", "check", "-l", f"\x1b[<0;{column};{row + 1}{phase}")

        for browsing in (False, True):
            if browsing:
                send("M-o", "]")
                wait_for("OUTPUT")
            for marker in ("DOUBLE_USER", "DOUBLE_ASSISTANT", "DOUBLE_THINKING", "DOUBLE_AFTER_THINKING",
                           "DOUBLE_TOOL", "DOUBLE_CUSTOM", "DOUBLE_SHELL"):
                pointer_click(marker)
                frame = wait_for("Enter copy")
                assert marker in frame, frame
                send("Escape")
                wait_for("Enter copy", False)
                wait_for("DOUBLE_DRAFT")
            pointer_click("DOUBLE_USER", False)
            pointer_click("DOUBLE_ASSISTANT", False)
            assert "Enter copy" not in tmux("capture-pane", "-p", "-t", "check")
            send("Left")
            pointer_click("DOUBLE_USER", False)
            time.sleep(0.45)
            pointer_click("DOUBLE_USER", False)
            assert "Enter copy" not in tmux("capture-pane", "-p", "-t", "check")
            send("Left")
            if browsing:
                send("Escape")
                wait_for("OUTPUT", False)
        # The reader renders markdown the way the transcript does, never the raw source text.
        pointer_click("DOUBLE_ASSISTANT")
        wait_for("Full output · Assistant")
        rendered = tmux("capture-pane", "-e", "-p", "-t", "check")
        heading = next(line for line in rendered.splitlines() if "DOUBLE_HEADING" in line)
        bold = next(line for line in rendered.splitlines() if "DOUBLE_BOLD" in line)
        assert "#" not in heading and "**" not in bold and "\x1b[1m" in bold, rendered
        send("Escape")
        wait_for("Enter copy", False)
        wait_for("DOUBLE_DRAFT")
        send("End", "C-u", "/reload", "Enter")
        wait_for("Reloaded")
        send("Escape")
        wait_for("OUTPUT", False)
        send("DOUBLE_DRAFT")
        pointer_click("DOUBLE_CUSTOM")
        wait_for("Enter copy")
        custom = tmux("capture-pane", "-e", "-p", "-t", "check")
        custom_line = next(line for line in custom.splitlines() if "DOUBLE_CUSTOM" in line)
        assert "**" not in custom_line, custom
        send("Escape")
        wait_for("Enter copy", False)
        wait_for("DOUBLE_DRAFT")
        print("PASS: double-click user, assistant, thinking, tool, custom and shell in editor and navigation; draft, slow/different clicks and reload", flush=True)
        tmux("kill-session", "-t", "check")
        session.write_text("".join(json.dumps(e) + "\n" for e in entries))
        wheel_fixture = Path(tmp, "wheel-fixture.ts")
        wheel_log = Path(tmp, "wheel.jsonl")
        wheel_fixture.write_text('''
import { appendFileSync, existsSync, unlinkSync, writeFileSync } from "node:fs";
import { Container } from "@earendil-works/pi-tui";
export default function(pi) {
  pi.on("session_start", (_event, ctx) => {
    ctx.ui.setWidget("wheel-probe", ui => {
      const flag = name => `${process.env.PI_CODING_AGENT_DIR}/${name}`;
      const stdoutWrite = process.stdout.write;
      const splitWrite = function(data, ...args) {
        if (typeof data === "string" && existsSync(flag("split-badge-frame"))
            && data.startsWith("\x1b[?2026h") && data.includes("Jump to latest message")) {
          const start = data.indexOf("Jump to latest message");
          const nextRow = /\\x1b\\[\\d+;\\d+H/.exec(data.slice(start));
          if (nextRow) {
            unlinkSync(flag("split-badge-frame"));
            const cut = start + nextRow.index;
            stdoutWrite.call(this, data.slice(0, cut));
            writeFileSync(flag("badge-frame-partial"), String(ui.scrollToEndIndicatorRect.row));
            const deadline = Date.now() + 10000;
            const signal = new Int32Array(new SharedArrayBuffer(4));
            while (!existsSync(flag("finish-badge-frame")) && Date.now() < deadline) Atomics.wait(signal, 0, 0, 20);
            const result = stdoutWrite.call(this, data.slice(cut), ...args);
            writeFileSync(flag("badge-frame-complete"), "ready");
            return result;
          }
        }
        const result = stdoutWrite.call(this, data, ...args);
        // pi hit-tests mouse input against its last painted frame, so the check needs that frame's size after a resize.
        if (typeof data === "string" && data.startsWith("\x1b[?2026h"))
          writeFileSync(flag("painted-size"), `${ui.terminal.columns}x${ui.terminal.rows}`);
        return result;
      };
      process.stdout.write = splitWrite;
      const timer = setInterval(() => {
        if (!existsSync(flag("move-badge"))) return;
        unlinkSync(flag("move-badge"));
        ctx.ui.setWidget("badge-height", ["BADGE_HEIGHT_CHANGED"], { placement: "belowEditor" });
      }, 20);
      const document = ui.layoutRoot.children[0].children[0];
      let sample;
      const restores = [];
      for (const child of document.children) {
        const render = child.render, mouse = child.handleMouse;
        child.render = function(width) {
          sample?.widths.push(width);
          return render.call(this, width);
        };
        child.handleMouse = function(event) {
          if (sample) sample.event = event;
          return mouse?.call(this, event);
        };
        restores.push(() => { child.render = render; child.handleMouse = mouse; });
      }
      const dispatch = ui.dispatchMouseToLayout;
      ui.dispatchMouseToLayout = function(event) {
        if (event.type !== "wheel") return dispatch.call(this, event);
        sample = { widths: [], contentWidth: document.mouseLayout.width,
          nativeRender: document.render === Container.prototype.render,
          nativeMouse: document.handleMouse === Container.prototype.handleMouse };
        try { return dispatch.call(this, event); }
        finally {
          appendFileSync(`${process.env.PI_CODING_AGENT_DIR}/wheel.jsonl`, JSON.stringify(sample) + "\\n");
          sample = undefined;
        }
      };
      return { render: () => [], invalidate() {}, dispose() {
        clearInterval(timer);
        if (process.stdout.write === splitWrite) process.stdout.write = stdoutWrite;
        ui.dispatchMouseToLayout = dispatch;
        for (const restore of restores) restore();
      } };
    }, { placement: "belowEditor" });
  });
}
''')
        wheel_entries = [entries[0], dict(type="message", id="wheel", parentId=None,
            timestamp=stamp, message=assistant(["\n\n".join(f"WHEEL_LINE_{i:03d} 中文🙂" for i in range(80))]))]
        session.write_text("".join(json.dumps(e) + "\n" for e in wheel_entries))
        wheel_command = command + ["-e", str(wheel_fixture)]
        tmux("new-session", "-d", "-s", "check", "-x", "120", "-y", "30", "-c", tmp, shlex.join(wheel_command))
        tmux("set-option", "-g", "exit-empty", "off")
        ensure_output("OUTPUT 1/1")

        def wheel_check(active, direction=65, x=20):
            before = tmux("capture-pane", "-p", "-t", "check")
            def positions(frame):
                return {int(match.group(1)): row for row, line in enumerate(frame.splitlines())
                        if (match := re.search(r"WHEEL_LINE_(\d+)", line))}
            def moved(frame):
                previous, current = positions(before), positions(frame)
                return any((current[line] - previous[line]) * (1 if direction == 65 else -1) < 0
                           for line in previous.keys() & current.keys())
            count = len(wheel_log.read_text().splitlines()) if wheel_log.exists() else 0
            tmux("send-keys", "-t", "check", "-l", f"\x1b[<{direction};{x};10M")
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                rows = wheel_log.read_text().splitlines() if wheel_log.exists() else []
                after = tmux("capture-pane", "-p", "-t", "check")
                if len(rows) > count and moved(after):
                    break
                time.sleep(0.05)
            assert moved(after), f"Native wheel did not visibly move transcript\n{before}\n{after}"
            assert after.count("Jump to latest message") <= 1, after
            assert len(rows) > count, "Native wheel dispatch did not reach fixture"
            sample = json.loads(rows[-1])
            print(f"wheel visible rows {positions(before)} -> {positions(after)}; cache instrumentation {sample}", flush=True)
            assert all(width == sample["contentWidth"] for width in sample["widths"]), (
                f"wheel relayout widths {sample['widths']} != content width {sample['contentWidth']}")
            assert sample["nativeRender"] == (not active) and sample["nativeMouse"] == (not active), sample
            if x > 2:
                event = sample["event"]
                assert event["width"] == sample["contentWidth"] and event["x"] == x - 1 - (2 if active else 0), event
                assert event["screenX"] == x - 1 and event["screenY"] == 9 and event["wheelDelta"] != 0, event
            else:
                assert "event" not in sample, sample

        def jump_to_latest():
            frame = wait_for("Jump to latest message")
            matches = [(row, line.index("Jump to latest message"))
                       for row, line in enumerate(frame.splitlines()) if "Jump to latest message" in line]
            assert len(matches) == 1, frame
            row, column = matches[0]
            tmux("send-keys", "-t", "check", "-l", f"\x1b[<0;{column + 8};{row + 1}M\x1b[<0;{column + 8};{row + 1}m")
            wait_for("WHEEL_LINE_079")
            tail = wait_for("Jump to latest message", False)
            assert "OUTPUT 1/1" in tail, tail

        def painted_size():
            painted = Path(tmp, "painted-size")
            return painted.read_text() if painted.exists() else None

        for width, height in ((120, 30), (32, 30), (120, 42), (60, 24)):
            tmux("resize-window", "-t", "check", "-x", str(width), "-y", str(height))
            # Until pi paints at the new size, it hit-tests the wheel against the old frame, and tmux still shows
            # that frame cut to the new size, so WHEEL_LINE_000 and wheel_check's `before` would be stale.
            deadline = time.monotonic() + 12
            while painted_size() != f"{width}x{height}" and time.monotonic() < deadline:
                time.sleep(0.05)
            assert painted_size() == f"{width}x{height}", f"pi had not painted at {width}x{height}: {painted_size()}"
            send("Home")
            wait_for("WHEEL_LINE_000")
            wheel_check(True)
            wheel_check(True, x=1)
            jump_to_latest()
            send("M-o")
            wait_for("OUTPUT", False)
            wait_for("WHEEL_LINE_079")
            wait_for("Jump to latest message", False)
            send("M-o")
            wait_for("OUTPUT 1/1")
        send("Home")
        wait_for("WHEEL_LINE_000")
        wait_for("Jump to latest message")
        Path(tmp, "split-badge-frame").touch()
        Path(tmp, "move-badge").touch()
        wait_file("badge-frame-partial")
        try:
            row = int(Path(tmp, "badge-frame-partial").read_text())
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                partial = tmux("capture-pane", "-p", "-t", "check")
                if "Jump to latest message" in partial.splitlines()[row]:
                    break
                time.sleep(0.05)
            else:
                raise AssertionError(f"New badge row was not delivered\n{partial}")
            assert partial.count("Jump to latest message") == 1, f"Duplicate badges in partial frame\n{partial}"
        finally:
            Path(tmp, "finish-badge-frame").touch()
        wait_file("badge-frame-complete")
        wait_for("BADGE_HEIGHT_CHANGED")
        jump_to_latest()
        send("Escape")
        wait_for("OUTPUT", False)
        wheel_check(False, direction=64)
        for _ in range(2):
            send("M-o", "Home")
            wait_for("WHEEL_LINE_000")
            wheel_check(True)
            send("x")
            wait_for("OUTPUT", False)
            wheel_check(False, direction=64)
        print("PASS: native wheel movement, content geometry, gutter fallback, resize, exact method restoration and re-entry", flush=True)
        print("PASS: Alt+O exits once, native badge click reaches the tail, and scrolling keeps at most one badge", flush=True)
        print("PASS: partial terminal frame never shows both old and new latest-message badges", flush=True)
        tmux("kill-session", "-t", "check")
        session.write_text("".join(json.dumps(e) + "\n" for e in entries))
        readiness = Path(tmp, "runtime-ready.ts")
        readiness.write_text('''
import { randomUUID } from "node:crypto";
import { writeFileSync } from "node:fs";
export default function(pi) {
  pi.on("session_start", (_event, ctx) => {
    const generation = randomUUID(); let rendered = false;
    // Runs after Build UI's widget settles navigation for this rendered frame.
    ctx.ui.setWidget("runtime-ready", () => ({ invalidate() {}, render() {
      if (!rendered) { writeFileSync(`${process.env.PI_CODING_AGENT_DIR}/runtime-ready`, generation); rendered = true; }
      return [];
    } }), { placement: "belowEditor" });
  });
}
''')
        command += ["-e", str(readiness)]
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "30", "-c", tmp, shlex.join(command))
        tmux("set-option", "-g", "exit-empty", "off")  # Keep this isolated server between fixtures; finally kills it.
        wait_for("Alt+K actions")
        send("保留草稿🙂")
        wait_for("保留草稿🙂")
        send("M-k")
        wait_for("Quick actions")
        send("Escape")
        wait_for("Quick actions", False)
        wait_for("保留草稿🙂")

        # Command selection must ask before replacing a draft; cancellation keeps it.
        send("M-k")
        wait_for("Quick actions")
        send("Enter")
        wait_for("Replace draft?")
        send("Escape")
        wait_for("保留草稿🙂")

        # Layout changes must preserve text and leave the native footer intact.
        send("M-k")
        wait_for("Quick actions")
        send(*(["Down"] * 7), "Enter")
        wait_for("π prompt", False)
        wait_for("保留草稿🙂")
        send("M-k")
        wait_for("Use compact layout")
        send(*(["Down"] * 7), "Enter")
        wait_for("Alt+K actions")
        wait_for("保留草稿🙂")
        for width in (32, 60, 120):
            tmux("resize-window", "-t", "check", "-x", str(width), "-y", "30")
            wait_for("π prompt")
            assert "保留草稿🙂" in wait_for("π prompt")

        # Browse the active branch only, then read every line of a long tool result.
        send("M-o")
        wait_for("OUTPUT 3/3")
        screen = wait_for("Enter full · p quote · ↑↓ select · ←→ fold · : search")
        assert "ABANDONED_BRANCH" not in screen
        assert "π prompt" in screen and "保留草稿🙂" in screen
        assert "Output browser" not in screen  # Main transcript, not a list overlay.
        assert screen.splitlines()[-1] == "OUTPUT 3/3", screen
        assert "ctrl+o to expand" in screen, screen
        assert "Jump to latest message" not in screen, screen  # Selecting the tail must not leave the badge.
        assert screen.count("↑↓ select") == 1 and "←→ fold" in screen and ": search" in screen, screen
        assert screen.count("Enter full") == 1 and screen.count("p quote") == 1, screen
        assert "y copy" not in screen and "PgUp/Dn" not in screen and "/ commands" not in screen, screen
        tmux("resize-window", "-t", "check", "-x", "32", "-y", "30")
        screen = wait_for("Enter full · p quote")
        assert any(line.lstrip().startswith("Enter full · p quote") for line in screen.splitlines()), screen
        tmux("resize-window", "-t", "check", "-x", "120", "-y", "30")
        wait_for("Enter full · p quote · ↑↓ select · ←→ fold · : search")
        # Lower-frequency shortcuts moved into help; this must show the selection context.
        send("M-k")
        wait_for("Quick actions")
        send(*(["Down"] * 9), "Enter")
        help_frame = wait_for("Output shortcuts")
        for key in ("PgUp/PgDn", "Home/End", "Shift+←/→", "y · copy", "p · append", "[ · collapse", "] · expand", "n/N"):
            assert key in help_frame, (key, help_frame)
        send("Escape")
        wait_for("Output shortcuts", False)
        wait_for("保留草稿🙂")
        send("M-o")
        wait_for("OUTPUT 3/3")
        # Real terminals also send releases, mouse motion and focus/protocol reports.
        # A following Up is the processing barrier: mode must survive, moving only once.
        for raw in ("\x1b[111;3:3u", "\x1b[57443;1:3u", "\x1b[1;1:3A",
                    "\x1b[<35;10;10M", "\x1b[I", "\x1b[O", "\x1b[?2026;1$y"):
            tmux("send-keys", "-t", "check", "-l", raw)
            send("Up")
            wait_for("OUTPUT 2/3")
            send("Down")
            wait_for("OUTPUT 3/3")
        # Page/boundary keys belong to selection only, not the main editor.
        send("Home")
        wait_for("OUTPUT 1/3")
        send("PageDown")
        wait_for("OUTPUT 3/3")
        send("PageUp")
        wait_for("OUTPUT 1/3")
        send("End")
        wait_for("OUTPUT 3/3")
        wait_for("Jump to latest message", False)  # Returning to the tail restores native follow.
        send("Home")
        wait_for("OUTPUT 1/3")
        # Copy whole source blocks without opening a reader or submitting.
        send("y")
        copied = wait_for("Copied block")
        assert clipboard.read_text() == "FIRST_BLOCK 中文🙂"
        clipboard_fail.touch()
        send("y")
        wait_for("Copy failed")
        clipboard_fail.unlink()
        # SGR clicks use visible transcript rows; blank/footer clicks do nothing.
        row = next(i + 1 for i, line in enumerate(copied.splitlines()) if "SECOND_BLOCK" in line)
        tmux("send-keys", "-t", "check", "-l", f"\x1b[<0;10;{row}M\x1b[<0;10;{row}m")
        wait_for("OUTPUT 2/3")
        tmux("send-keys", "-t", "check", "-l", "\x1b[<0;1;30M\x1b[<0;1;30m")
        send("y")  # Processing barrier and proof that the miss did not change selection.
        focused = wait_for("Copied block").split("π prompt", 1)[0]
        assert next(line for line in focused.splitlines() if "SECOND_BLOCK" in line).lstrip().startswith("›"), focused
        assert next(line for line in focused.splitlines() if "print('intact')" in line).lstrip().startswith("│"), focused
        assert next(line for line in focused.splitlines() if "FIRST_BLOCK" in line).lstrip().startswith("●"), focused
        assert clipboard.read_text() == "SECOND_BLOCK\n```python\nprint('intact')\n```"
        # Pointer motion tints only the hovered block gutter; the keyboard selection stays put.
        def gutter_of(marker):
            frame = tmux("capture-pane", "-e", "-p", "-t", "check")
            line = next(line for line in frame.splitlines() if marker in line)
            # The gutter is the first cell; the native scrollbar draws a muted "│" at the right edge.
            return re.match(r"(?:\x1b\][^\x07\x1b]*(?:\x07|\x1b\\))?((?:\x1b\[[0-9;]*m)*)([│›])", line)
        hover_row = next(i + 1 for i, line in enumerate(focused.splitlines()) if "FIRST_BLOCK" in line)
        tmux("send-keys", "-t", "check", "-l", f"\x1b[<35;10;{hover_row}M")
        deadline = time.monotonic() + 12
        gutter = None
        while time.monotonic() < deadline:
            gutter = gutter_of("FIRST_BLOCK")
            if gutter and gutter.group(2) == "│":
                break
            time.sleep(0.05)
        assert gutter and gutter.group(2) == "│" and "38;5;39" not in gutter.group(1), gutter
        assert "OUTPUT 2/3" in tmux("capture-pane", "-p", "-t", "check")  # Hover never moves the selection.
        send("Home")  # Keyboard navigation is independent; any key clears the tint.
        wait_for("OUTPUT 1/3")
        assert gutter_of("FIRST_BLOCK").group(2) == "›", gutter_of("FIRST_BLOCK")
        assert not gutter_of("SECOND_BLOCK"), gutter_of("SECOND_BLOCK")
        # Quote appends the block to the draft; the taller draft must not change the selection.
        send("p")
        quoted = wait_for("Quoted block")
        editor = quoted.split("π prompt", 1)[1].split("Enter full", 1)[0]
        assert re.search(r"保留草稿🙂\s*\n\s*FIRST_BLOCK 中文🙂", editor), editor
        wait_for("OUTPUT 1/3")
        send("Home", ":")
        box = wait_for("Search blocks")
        # The prompt's label can land a frame before its border; wait for the whole box.
        deadline = time.monotonic() + 12
        while not ("╭" in box and "│ :" in box and "╯" in box) and time.monotonic() < deadline:
            time.sleep(0.05)
            box = tmux("capture-pane", "-p", "-t", "check")
        assert "╭" in box and "│ :" in box and "╯" in box, box
        assert box.splitlines()[-1] == "OUTPUT 1/3", box
        assert box.count("Enter keep") == 1 and box.count("Esc clear") == 1, box
        assert "y copy" not in box and "p quote" not in box and box.count("←→ fold") == 1, box
        assert "/ commands" not in box and "@ files" not in box and "! shell" not in box, box
        assert "Alt+K actions" not in box and "Alt+O edit" not in box, box
        # Keys still work without permanent hints; help retains the search context after closing it.
        send("M-k")
        wait_for("Quick actions")
        wait_for("Search blocks", False)
        wait_for("OUTPUT", False)
        send(*(["Down"] * 9), "Enter")
        help_frame = wait_for("Search shortcuts")
        assert "including n/N/y/p" in help_frame and "Alt+O" in help_frame and "Ctrl+U" in help_frame, help_frame
        assert "collapse/expand" in help_frame and "Ctrl+B/F" in help_frame, help_frame
        send("Escape")
        wait_for("Search shortcuts", False)
        wait_for("保留草稿🙂")
        wait_for("FIRST_BLOCK 中文🙂")
        send("M-o")
        wait_for("OUTPUT 3/3")
        send(":")
        wait_for("Search blocks")
        send("M-o")
        wait_for("Search blocks", False)
        wait_for("OUTPUT", False)
        wait_for("保留草稿🙂")
        wait_for("FIRST_BLOCK 中文🙂")
        send("M-o", "Home", ":")
        wait_for("Search blocks")
        send("first_block")
        wait_for("1/1 matches")
        wait_for(": first_block")
        colored = tmux("capture-pane", "-e", "-p", "-t", "check")
        keyword_line = next(line for line in colored.splitlines() if "FIRST_BLOCK" in line)
        assert re.search(r"\x1b\[(?:\d+;)*7(?:;\d+)*m", keyword_line), keyword_line
        send("Enter")
        wait_for("Search blocks", False)
        wait_for("1/1 matches")
        frame = wait_for("↑↓ select")
        assert frame.splitlines()[-1] == "OUTPUT 1/3 · 1/1 matches", frame
        assert frame.count("↑↓ select") == 1 and frame.count("p quote") == 1 and "/ commands" not in frame, frame
        send("n", "N")
        wait_for("OUTPUT 1/3")
        # Kitty may report ':' as Shift+semicolon, rather than the literal character.
        tmux("send-keys", "-t", "check", "-l", "\x1b[59;2u")
        wait_for("Search blocks")
        send("C-u")
        wait_for("Search keyword")
        # n/N, y/p and punctuation are text while editing, not navigation/copy/quote keys.
        send("nNy/p[]")
        wait_for(": nNy/p[]")
        wait_for("0/0 matches")
        send("C-b", "BSpace")
        wait_for(": nNy/p]")
        send("C-f", "BSpace")
        wait_for(": nNy/p")
        send("End", "C-u")
        wait_for("Search keyword")
        tmux("send-keys", "-t", "check", "-l", "\x1b[200~中文nN🙂\x1b[201~")
        box = wait_for(": 中文nN🙂")
        cursor_row = int(tmux("display-message", "-p", "-t", "check", "#{cursor_y}"))
        field_row = next(i for i, line in enumerate(box.splitlines()) if ": 中文nN🙂" in line)
        assert cursor_row == field_row, (cursor_row, field_row)  # IME anchor belongs to search, not the draft.
        for width in (32, 120):
            tmux("resize-window", "-t", "check", "-x", str(width), "-y", "30")
            top = "╭─ Search blocks · 0/0 matches "
            box = wait_for(top + "─" * max(0, width - len(top) - 1) + "╮")
            field = next(line for line in box.splitlines() if ": 中文nN🙂" in line)
            assert field.lstrip().startswith("│") and field.rstrip().endswith("│"), field
        send("C-u")
        wait_for("Search keyword")
        colored = tmux("capture-pane", "-e", "-p", "-t", "check")
        keyword_line = next(line for line in colored.splitlines() if "FIRST_BLOCK" in line)
        assert not re.search(r"\x1b\[(?:\d+;)*7(?:;\d+)*m", keyword_line), keyword_line
        send("Enter")
        wait_for("Search blocks", False)
        wait_for("保留草稿🙂")
        wait_for("FIRST_BLOCK 中文🙂")
        assert clipboard.read_text() == "SECOND_BLOCK\n```python\nprint('intact')\n```"
        send("Home")
        wait_for("OUTPUT 1/3")
        send("Down")
        wait_for("OUTPUT 2/3")
        send("Escape")
        wait_for("OUTPUT", False)
        # Slash is no longer search; it returns to ordinary editor input.
        send("M-o")
        wait_for("OUTPUT 3/3")
        send("/")
        wait_for("OUTPUT", False)
        wait_for("FIRST_BLOCK 中文🙂/")
        wait_for("Search blocks", False)
        send("BSpace")
        wait_for("FIRST_BLOCK 中文🙂/", False)
        # Remove only the quoted second draft line before the original reload checks.
        send("C-u", "BSpace", "M-o")
        wait_for("OUTPUT 3/3")
        send("Enter")
        wait_for("Full output · 3/3")
        wait_for("› TOOL_LINE_000")
        wait_for("Line 1/80")
        wait_for(f"o full: {full_output}")
        colored = tmux("capture-pane", "-e", "-p", "-t", "check")
        focused_line = next(line for line in colored.splitlines() if "TOOL_LINE_000" in line)
        assert "\x1b[48;" not in focused_line, focused_line  # Focus does not repaint plain reader text.
        # o loads the complete output from disk; o again returns to the stored block.
        send("o")
        wait_for("Loaded full output")
        wait_for("FULL_EXTRA_LINE_00")
        assert "TOOL_LINE_000" not in tmux("capture-pane", "-p", "-t", "check")
        # A reserved gutter reflows rather than clipping the right edge, including CJK/emoji.
        tmux("resize-window", "-t", "check", "-x", "32", "-y", "30")
        send("End")
        wrapped = wait_for("WRAP_END")
        assert wrap_line in "".join(line[2:].rstrip() for line in wrapped.splitlines()[2:-2]), wrapped
        assert sum(line.startswith("›") for line in wrapped.splitlines()[2:-2]) == 1, wrapped
        tmux("resize-window", "-t", "check", "-x", "120", "-y", "30")
        send("Home")
        wait_for("› FULL_EXTRA_LINE_00")
        send("o")
        wait_for("Back to block output")
        wait_for("TOOL_LINE_000")
        # A missing file reports instead of failing silently.
        send("o")
        wait_for("FULL_EXTRA_LINE_00")
        full_output.unlink()
        send("o")
        wait_for("Back to block output")
        send("o")
        wait_for("Could not read full output")
        # A failed load keeps the stored block; there is nothing to toggle back to.
        wait_for("TOOL_LINE_000")
        send("Down")
        moved = wait_for("Line 2/80")
        assert "› TOOL_LINE_001" in moved and "› TOOL_LINE_000" not in moved, moved
        send("Enter")
        copied = wait_for("Copied line 2")
        assert copied.splitlines()[-1].startswith("Enter copy · p quote"), copied
        assert clipboard.read_text() == "TOOL_LINE_001"
        clipboard_fail.touch()
        send("Enter")
        wait_for("Copy failed")
        clipboard_fail.unlink()
        # Search jumps and highlights immediately, without submitting the query.
        send(":", "TOOL_LINE_04")
        box = wait_for("\nLine ")
        assert "╭" in box and "│ :" in box and "╯" in box, box
        footer = box.splitlines()[-1]
        assert footer.startswith("Line ") and "Enter" not in footer and "↑↓" not in footer, footer
        assert box.count("Enter/Esc return") == 1 and "Enter copy" not in footer and "p quote" not in footer, box
        wait_for("1/10 matches")
        wait_for("TOOL_LINE_040")
        send("5")
        wait_for("1/1 matches")
        search_frame = tmux("capture-pane", "-e", "-p", "-t", "check")
        keyword_line = next(line for line in search_frame.splitlines() if "TOOL_LINE_045" in line and not line.lstrip().startswith("│ :"))
        assert re.search(r"\x1b\[(?:\d+;)*7(?:;\d+)*m", keyword_line), keyword_line
        send("Escape")
        wait_for("Search: TOOL_LINE_045")
        send("Enter")
        wait_for("Copied line 46")
        assert clipboard.read_text() == "TOOL_LINE_045"
        send(":", "C-u", "NOT_FOUND")
        wait_for("0/0 matches")
        send("Escape", "Home", ":", "C-u", "TOOL_LINE_04", "Enter")
        wait_for("1/10 matches")
        send("n")
        wait_for("2/10 matches")
        send("N")
        wait_for("1/10 matches")
        # A lone Esc immediately followed by another key parses as Alt+key. Reopen search,
        # clear it, then close it before V, so a stale frame cannot satisfy the wait.
        send(":")
        wait_for(": TOOL_LINE_04")
        send("C-u")
        wait_for("Search keyword")
        send("Escape")
        wait_for("↑↓ move")
        # Multi-line selection copies the selected rows as plain lines.
        send("V")
        wait_for("selected 1 line")
        send("Down", "Down")
        selected = wait_for("selected 3 lines")
        assert "│ TOOL_LINE_040" in selected and "│ TOOL_LINE_041" in selected and "› TOOL_LINE_042" in selected, selected
        colored = tmux("capture-pane", "-e", "-p", "-t", "check")
        for line in colored.splitlines():
            if any(text in line for text in ("TOOL_LINE_040", "TOOL_LINE_041", "TOOL_LINE_042")):
                assert "\x1b[48;" not in line, line
        send("Enter")
        wait_for("Copied 3 lines")
        assert clipboard.read_text() == "TOOL_LINE_040\nTOOL_LINE_041\nTOOL_LINE_042"
        # Esc clears the selection but keeps the reader open.
        send("Escape")
        wait_for("selected 3 lines", False)
        wait_for("↑↓ move")
        wait_for("Line 43/80")
        send("End")
        wait_for("TOOL_LINE_079")
        send("Home")
        wait_for("TOOL_LINE_000")
        send("PageDown")
        wait_for("Line 27/80")
        wait_for("TOOL_LINE_026")
        for width in (32, 80):
            tmux("resize-window", "-t", "check", "-x", str(width), "-y", "20")
            wait_for("Full output")
            send("End")
            frame = wait_for("TOOL_LINE_079")
            assert frame.splitlines()[-1].startswith("Enter copy · p quote"), frame
        send("Escape")
        wait_for("OUTPUT 3/3")
        send("Up")
        wait_for("OUTPUT 2/3")
        send("Enter")
        wait_for("Full output · 2/3 · Assistant")
        wait_for("print('intact')")
        send("Escape", "Up")
        wait_for("OUTPUT 1/3")
        colored = tmux("capture-pane", "-e", "-p", "-t", "check")
        selected_line = next(line for line in colored.splitlines() if "FIRST_BLOCK" in line)
        assert "\x1b[48;" not in selected_line, selected_line  # Assistant focus preserves its native background.
        assert re.search(r"\x1b\[(?:38;5;39|38;2;0;175;255)m›", selected_line), selected_line
        send("Enter")
        wait_for("Full output · 1/3 · Assistant")  # Text alone is already visible before the reader mounts.
        send(":", "中文")
        wait_for("1/1 matches")
        send("Escape")
        wait_for("Search: 中文")
        send("Enter")
        wait_for("Copied line 1")
        assert clipboard.read_text() == "FIRST_BLOCK 中文🙂"
        send("Escape", "Down")
        wait_for("OUTPUT 2/3")
        send("Escape")
        unfocused = wait_for("OUTPUT", False).split("π prompt", 1)[0]
        assert not any(line.startswith(("›", "│")) for line in unfocused.splitlines()), unfocused
        assert "Jump to latest message" not in unfocused, unfocused  # Exiting at the tail leaves no badge.
        wait_for("保留草稿🙂")

        # Reload the actual extension runtime, then verify navigation still works.
        reload_runtime()
        # Reload scrolls the transient "Reloaded" notice away by re-entering selection.
        wait_for("OUTPUT 3/3")
        wait_for("↑↓ select")
        send("重载后草稿🙂", "M-o")
        wait_for("OUTPUT 3/3")
        send("Up")
        wait_for("OUTPUT 2/3")
        send("Enter")
        wait_for("Full output · 2/3 · Assistant")  # Text alone is already visible before the reader mounts.
        wait_for("print('intact')")
        send("Escape")
        wait_for("OUTPUT 2/3")
        send("Escape")
        wait_for("OUTPUT", False)
        wait_for("重载后草稿🙂")
        # Typing a reload command while selecting must detach the old renderer/listener.
        send("M-o")
        wait_for("OUTPUT 3/3")
        reload_runtime()
        wait_for("OUTPUT 3/3")  # Empty editor re-enters selection; the old listener must not eat Up.
        send("Up")
        wait_for("OUTPUT 2/3")  # One key, one movement even after repeated reload.
        send("Escape")
        wait_for("OUTPUT", False)

        # Encoded Unicode and bracketed paste ARE editing input, unlike protocol reports.
        send("KEEP_EDIT", "M-o")
        wait_for("OUTPUT 3/3")
        tmux("send-keys", "-t", "check", "-l", "\x1b[20013u")
        wait_for("KEEP_EDIT中")
        wait_for("OUTPUT", False)
        send("M-o")
        wait_for("OUTPUT 3/3")
        tmux("send-keys", "-t", "check", "-l", "\x1b[200~粘贴🙂:3F\x1b[201~")
        wait_for("KEEP_EDIT中粘贴🙂:3F")
        wait_for("OUTPUT", False)

        # Empty-draft action is staged in the editor, never executed automatically.
        send("C-u", "M-k")
        wait_for("Quick actions")
        send("Enter")
        wait_for("Quick actions", False)
        wait_for("/model")
        assert "Error" not in tmux("capture-pane", "-p", "-t", "check")
        send("C-u", "/new", "Enter")
        wait_for("New session started")
        wait_for("FIRST_BLOCK", False)
        send("M-o")
        wait_for("No completed text output")
        send("!printf SHELL_EXTRA", "Enter")
        wait_for("$ printf SHELL_EXTRA")
        wait_for("\n SHELL_EXTRA\n")
        send("M-o")
        wait_for("OUTPUT 1/1")
        send("Enter")
        wait_for("Full output · 1/1 · Shell")
        wait_for("SHELL_EXTRA")
        send("Escape")
        wait_for("OUTPUT 1/1")
        send("Escape")
        wait_for("OUTPUT", False)
        # Fresh fixture: historical edit diff, missing metadata, and failed edit.
        # No edit is executed; the current file deliberately differs from the saved diff.
        tmux("kill-session", "-t", "check")
        Path(tmp, "history.ts").write_text("FILE_CURRENT_SHOULD_NOT_APPEAR\n")
        saved_diff = " 1 CONTEXT\n-2 OLD_SAVED\n+2 NEW_SAVED 中文🙂[x]\n" + "\n".join(
            f"+{i + 3} ADDED_LINE_{i:03d}" for i in range(60)) + "\n+63 LAST_DIFF_ROW"
        # Real edit results carry details.patch; the display diff above drops its headers.
        saved_patch = ("--- a/history.ts\n+++ b/history.ts\n@@ -1,2 +1,62 @@\n"
                       + " CONTEXT\n-OLD_SAVED\n+NEW_SAVED 中文🙂[x]\n"
                       + "".join(f"+ADDED_LINE_{i:03d}\n" for i in range(60)))
        calls = []
        results = []
        parent = "answer"
        for ident, path, details, error, text in [
            ("saved-edit", "history.ts", dict(diff=saved_diff, patch=saved_patch, firstChangedLine=2), False, ""),
            ("no-diff", "no-diff.ts", None, False, "EDIT_WITHOUT_METADATA"),
            ("failed-edit", "failed.ts", dict(diff="-1 STALE_DIFF\n+1 MUST_NOT_SHOW"), True, "PERMISSION_DENIED_FIXTURE"),
        ]:
            calls.append(dict(type="toolCall", id=ident, name="edit", arguments={
                "path": path, "edits": [{"oldText": "OLD_SAVED", "newText": "NEW_SAVED"}]}))
            message = dict(role="toolResult", toolCallId=ident, toolName="edit",
                           content=[dict(type="text", text=text)], details=details,
                           isError=error, timestamp=1767225600000)
            results.append(dict(type="message", id=ident, parentId=parent, timestamp=stamp, message=message))
            parent = ident
        entries[1]["message"]["content"] = entries[1]["message"]["content"][:2] + calls
        session.write_text("".join(json.dumps(e) + "\n" for e in entries[:2] + results))
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "30", "-c", tmp, shlex.join(command))
        wait_for("Alt+K actions")
        send("DIFF_DRAFT", "M-o")
        wait_for("OUTPUT 5/5")
        send("Enter")
        error_screen = wait_for("Edit error · failed.ts")
        wait_for("PERMISSION_DENIED_FIXTURE")
        assert "STALE_DIFF" not in error_screen and "MUST_NOT_SHOW" not in error_screen
        send("Escape", "Up")
        wait_for("OUTPUT 4/5")
        send("Enter")
        wait_for("Edit result · no-diff.ts")
        wait_for("No saved diff is available")
        send("Escape", "Up")
        wait_for("OUTPUT 3/5")
        copied_before = clipboard.read_text()
        send("y")
        wait_for("Block has no text")
        assert clipboard.read_text() == copied_before
        send("p")
        wait_for("Block has no text")
        wait_for("OUTPUT 3/5")
        send("Enter")
        wait_for("Edit diff · history.ts")
        diff_screen = wait_for("NEW_SAVED")
        assert "-2 OLD_SAVED" in diff_screen and "+2 NEW_SAVED" in diff_screen
        assert "EDIT_SUCCESS" not in diff_screen and "FILE_CURRENT_SHOULD_NOT_APPEAR" not in diff_screen
        colored = tmux("capture-pane", "-e", "-p", "-t", "check")
        removed = next(line for line in colored.splitlines() if "OLD_SAVED" in line)
        added = next(line for line in colored.splitlines() if "NEW_SAVED" in line)
        foreground = r"\x1b\[(?:3[0-7]|9[0-7]|38;[0-9;]+)m"
        removed_colors = re.findall(foreground, removed)
        added_colors = re.findall(foreground, added)
        assert removed_colors and added_colors and removed_colors[-1] != added_colors[-1], (removed, added)
        # Diff readers copy the whole saved patch, not the selected line or the display diff.
        expected_patch = saved_patch
        send(":", "中文🙂[x]")
        wait_for("1/1 matches")
        send("Escape")
        wait_for("Search: 中文🙂[x]")
        send("Enter")
        wait_for("Copied patch")
        assert clipboard.read_text() == expected_patch
        assert "\x1b" not in clipboard.read_text()
        # A selection narrows the copy to the matching subset of the saved patch.
        send(":", "C-u", "CONTEXT")
        wait_for("1/1 matches")
        send("Escape")
        wait_for("Search: CONTEXT")
        send("V")
        wait_for("selected 1 line")
        send("Down", "Down")
        wait_for("selected 3 lines")
        send("Enter")
        wait_for("Copied patch (3 lines)")
        assert clipboard.read_text() == (
            "--- history.ts\n+++ history.ts\n@@ -1,2 +1,2 @@\n"
            " CONTEXT\n-OLD_SAVED\n+NEW_SAVED 中文🙂[x]\n")  # pi's own generator: no a/ b/ prefixes.
        send("Escape")
        wait_for("selected 3 lines", False)
        wait_for("↑↓ move")
        # Selecting only non-diff rows reports instead of copying something wrong.
        send(":", "C-u", "edit history.ts")
        wait_for("1/1 matches")
        send("Escape")
        wait_for("Search: edit history.ts")
        send("V")
        wait_for("selected 1 line")
        send("Enter")
        wait_for("Selection has no diff lines")
        send("Escape")
        wait_for("selected 1 line", False)
        send("End")
        wait_for("LAST_DIFF_ROW")
        tmux("resize-window", "-t", "check", "-x", "32", "-y", "20")
        send("End")
        wait_for("LAST_DIFF_ROW")
        send("Escape")
        wait_for("OUTPUT 3/5")
        send("Escape")
        wait_for("OUTPUT", False)
        wait_for("DIFF_DRAFT")
        reload_runtime()
        wait_for("Reloaded")
        ensure_output("OUTPUT 5/5")
        send("Up")
        wait_for("OUTPUT 4/5")
        send("Up")
        wait_for("OUTPUT 3/5")
        send("Enter")
        wait_for("Edit diff · history.ts")
        wait_for("NEW_SAVED")
        send(":", "old_saved")
        wait_for("1/1 matches")
        send("Escape")
        wait_for("Search: old_saved")
        send("Enter")
        wait_for("Copied patch")
        assert clipboard.read_text() == expected_patch
        # Isolated fixture: quoting lines into the prompt, plus the full-output path hint.
        # A separate session keeps the leftover quoted draft away from earlier checks.
        tmux("kill-session", "-t", "check")
        full_path = tmp + "-full-output.txt"
        quote_msg = dict(role="toolResult", toolCallId="quote-call", toolName="bash",
                         content=[dict(type="text", text="\n".join(f"QUOTE_LINE_{i:02d}" for i in range(40)))],
                         details=dict(fullOutputPath=full_path), isError=False, timestamp=1767225600000)
        quote_call = dict(type="toolCall", id="quote-call", name="bash", arguments={"command": "printf quote"})
        quote_assistant = dict(role="assistant", content=[dict(type="text", text="QUOTE_BLOCK")]
                               + [quote_call], api="openai-completions", provider="openai",
                               model="gpt-4o", usage=usage, stopReason="toolUse", timestamp=1767225600000)
        quote_entries = [dict(type="session", version=3, id="build-ui-quote", timestamp=stamp, cwd=tmp),
                         dict(type="message", id="qa", parentId=None, timestamp=stamp, message=quote_assistant),
                         dict(type="message", id="qt", parentId="qa", timestamp=stamp, message=quote_msg)]
        session.write_text("".join(json.dumps(e) + "\n" for e in quote_entries))
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "30", "-c", tmp, shlex.join(command))
        wait_for("Alt+K actions")
        ensure_output("OUTPUT 2/2")
        send("Enter")
        wait_for("Line 1/40")
        wait_for(f"full: {full_path}")
        send("V")
        wait_for("selected 1 line")
        send("Down")
        wait_for("selected 2 lines")
        send("p")
        wait_for("OUTPUT 2/2")  # Quote closes the reader and returns to block selection.
        quoted = tmux("capture-pane", "-p", "-t", "check")
        assert "QUOTE_LINE_00" in quoted and "QUOTE_LINE_01" in quoted, quoted
        assert "QUOTE_LINE_02" not in quoted, quoted
        # Isolated fixture: left/right fold tool output, edit diffs, and thinking.
        tmux("kill-session", "-t", "check")
        fold_assistant = dict(
            role="assistant",
            content=[
                dict(type="thinking", thinking="THINK_FOLD_BODY"),
                dict(type="text", text="AFTER_THINK"),
                dict(type="toolCall", id="fold-edit", name="edit", arguments={
                    "path": "fold-target.ts", "edits": [{"oldText": "OLD_FOLD", "newText": "EDIT_FOLD_ADDED"}]}),
                dict(type="toolCall", id="fold-bash", name="bash", arguments={"command": "printf bashfold"}),
            ],
            api="openai-completions", provider="openai", model="gpt-4o", usage=usage,
            stopReason="toolUse", timestamp=1767225600000,
        )
        fold_edit = dict(role="toolResult", toolCallId="fold-edit", toolName="edit",
                         content=[dict(type="text", text="EDIT_FOLD_OK")],
                         details=dict(diff=" 1 CONTEXT\n-2 OLD_FOLD\n+2 EDIT_FOLD_ADDED\n", firstChangedLine=2),
                         isError=False, timestamp=1767225600000)
        fold_bash = dict(role="toolResult", toolCallId="fold-bash", toolName="bash",
                         content=[dict(type="text", text="\n".join(f"BASH_FOLD_{i:02d}" for i in range(30)))],
                         isError=False, timestamp=1767225600000)
        parent = "fa"
        fold_entries = [dict(type="session", version=3, id="build-ui-fold", timestamp=stamp, cwd=tmp),
                        dict(type="message", id="fa", parentId=None, timestamp=stamp, message=fold_assistant)]
        for ident, message in (("fe", fold_edit), ("fb", fold_bash)):
            fold_entries.append(dict(type="message", id=ident, parentId=parent, timestamp=stamp, message=message))
            parent = ident
        session.write_text("".join(json.dumps(e) + "\n" for e in fold_entries))
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "30", "-c", tmp, shlex.join(command))
        wait_for("Alt+K actions")
        ensure_output("OUTPUT 4/4")
        wait_for("$ printf bashfold")
        send("Right")
        wait_for("BASH_FOLD_00")
        send("Left")
        # The preview can sit below the viewport; the native header disappearing is the fold.
        wait_for("$ printf bashfold", False)
        wait_for("bash printf bashfold")
        pointer_click("bash printf bashfold")
        wait_for("Enter copy")
        wait_for("BASH_FOLD_00")
        send("Escape")
        wait_for("Enter copy", False)
        # Keys that reach pi before it paints a fold land inside the fold's deferred reveal; the view
        # must follow the new selection, not return to the folded block or follow the grown end.
        send_together("Right", "Up")
        wait_for("OUTPUT 3/4")
        wait_for("EDIT_FOLD_ADDED")
        send("Down", "Left")
        wait_for("OUTPUT 4/4")
        wait_for("$ printf bashfold", False)
        wait_for("bash printf bashfold")
        send("Right")
        wait_for("$ printf bashfold")
        send("Up")
        wait_for("OUTPUT 3/4")
        wait_for("EDIT_FOLD_ADDED")
        send("Left")
        wait_for("EDIT_FOLD_ADDED", False)
        wait_for("edit fold-target.ts")
        pointer_click("edit fold-target.ts")
        wait_for("Edit diff · fold-target.ts")
        wait_for("EDIT_FOLD_ADDED")
        send("Escape")
        wait_for("Enter copy", False)
        # The same race moving up from a block expanded in place.
        send_together("Right", "Up", "Up")
        wait_for("OUTPUT 1/4")
        wait_for("THINK_FOLD_BODY")
        send("Down", "Down", "Left")
        wait_for("OUTPUT 3/4")
        wait_for("EDIT_FOLD_ADDED", False)
        wait_for("edit fold-target.ts")
        send("Right")
        wait_for("EDIT_FOLD_ADDED")
        send("Up", "Up")
        wait_for("OUTPUT 1/4")
        wait_for("THINK_FOLD_BODY")
        send("Left")
        wait_for("THINK_FOLD_BODY", False)
        wait_for("Thinking")
        pointer_click("Thinking")
        wait_for("Enter copy")
        wait_for("THINK_FOLD_BODY")
        send("Escape")
        wait_for("Enter copy", False)
        send("Right")
        wait_for("THINK_FOLD_BODY")
        send("Down")
        wait_for("OUTPUT 2/4")
        wait_for("AFTER_THINK")
        send("Left")
        wait_for("AFTER_THINK")
        # Search owns typing, but left/right must still fold the selected result without closing it.
        send(":")
        wait_for("Search blocks")
        for query, marker, position in (("bash_fold_", "$ printf bashfold", "4/4"),
                                        ("edit_fold_ok", "EDIT_FOLD_ADDED", "3/4"),
                                        ("think_fold_body", "THINK_FOLD_BODY", "1/4")):
            send("C-u", query)
            wait_for(f": {query}")
            wait_for(f"OUTPUT {position}")
            wait_for("1/1 matches")
            send("Right")
            wait_for(marker)
            send("Left")
            wait_for(marker, False)
            wait_for("Search blocks")
            wait_for(f": {query}")
            send("Right")
            frame = wait_for(marker)
            assert "Search blocks" in frame and f": {query}" in frame, frame
            assert frame.splitlines()[-1] == f"OUTPUT {position}", frame
        # The thought is still searchable/highlighted after being expanded in the search dialog.
        colored = tmux("capture-pane", "-e", "-p", "-t", "check")
        thought = next(line for line in colored.splitlines() if "THINK_FOLD_BODY" in line)
        assert re.search(r"\x1b\[(?:\d+;)*7(?:;\d+)*m", thought), thought
        send("Escape")
        wait_for("Search blocks", False)
        # Leaving selection mode right after a fold must restore the view it entered with (the followed
        # end), not let the fold's pending reveal scroll back to the folded thought.
        send_together("Left", "C-c")
        wait_for("OUTPUT", False)
        wait_for("BASH_FOLD_29")
        wait_for("Jump to latest message", False)
        # Two turns: older tools and thinking collapse; the latest turn stays open and selected.
        tmux("kill-session", "-t", "check")
        def turn_assistant(texts, calls, thinking=None):
            content = []
            if thinking:
                content.append(dict(type="thinking", thinking=thinking))
            content.extend(dict(type="text", text=text) for text in texts)
            content.extend(calls)
            return dict(role="assistant", content=content, api="openai-completions", provider="openai",
                        model="gpt-4o", usage=usage, stopReason="toolUse" if calls else "stop",
                        timestamp=1767225600000)
        old_call = dict(type="toolCall", id="old-bash", name="bash", arguments={"command": "printf oldturn"})
        new_call = dict(type="toolCall", id="new-bash", name="bash", arguments={"command": "printf newturn"})
        messages = [
            ("u1", None, dict(role="user", content="USER_OLD", timestamp=1767225600000)),
            ("a1", "u1", turn_assistant(["OLD_ASSIST"], [old_call], thinking="THINK_OLD")),
            ("t1", "a1", dict(role="toolResult", toolCallId="old-bash", toolName="bash",
                                 content=[dict(type="text", text="\n".join(f"OLD_TURN_LINE_{i:02d}" for i in range(20)))],
                                 isError=False, timestamp=1767225600000)),
            ("u2", "t1", dict(role="user", content="USER_NEW", timestamp=1767225600000)),
            ("a2", "u2", turn_assistant(["NEW_TURN_TEXT"], [new_call])),
            ("t2", "a2", dict(role="toolResult", toolCallId="new-bash", toolName="bash",
                                 content=[dict(type="text", text="\n".join(f"NEW_TURN_LINE_{i:02d}" for i in range(8)))],
                                 isError=False, timestamp=1767225600000)),
        ]
        turn_entries = [dict(type="session", version=3, id="build-ui-turns", timestamp=stamp, cwd=tmp)]
        for ident, parent, message in messages:
            turn_entries.append(dict(type="message", id=ident, parentId=parent, timestamp=stamp, message=message))
        session.write_text("".join(json.dumps(e) + "\n" for e in turn_entries))
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "30", "-c", tmp, shlex.join(command))
        wait_for("Alt+K actions")
        ensure_output("OUTPUT 7/7")
        wait_for("Thinking...")
        wait_for("bash printf oldturn")
        wait_for("NEW_TURN_TEXT")
        wait_for("OLD_TURN_LINE_19", False)
        wait_for("THINK_OLD", False)
        wait_for("NEW_TURN_LINE_00", False)
        send("]")
        wait_for("NEW_TURN_LINE_00")
        send("[")
        wait_for("NEW_TURN_LINE_00", False)
        # Both roles carry a themed dot; the user dot uses the accent foreground, never a hardcoded color.
        def dot_of(marker):
            frame = tmux("capture-pane", "-e", "-p", "-t", "check")
            # The native message background sits between the dot foreground and the glyph.
            return re.search(r"\x1b\[(?:38;5;39|38;2;0;175;255)m(?:\x1b\[[0-9;]*m)*●",
                             next(line for line in frame.splitlines() if marker in line))
        send("S-Left")
        wait_for("OUTPUT 5/7")
        wait_for("USER_NEW")
        user_line = next(line for line in tmux("capture-pane", "-e", "-p", "-t", "check").splitlines() if "USER_NEW" in line)
        assert dot_of("USER_NEW"), user_line
        assert "\x1b[1m" in user_line, user_line  # User prompts stay bold.
        send("S-Left")
        wait_for("OUTPUT 1/7")
        wait_for("USER_OLD")
        assert dot_of("USER_OLD"), tmux("capture-pane", "-e", "-p", "-t", "check")
        send("S-Right")
        wait_for("OUTPUT 5/7")
        send(":")
        wait_for("Search blocks")
        send("user_")
        wait_for("2/2 matches")
        send("Up")
        wait_for("OUTPUT 1/7")
        wait_for("1/2 matches")
        send("Down")
        wait_for("OUTPUT 5/7")
        wait_for("2/2 matches")
        send("Enter")
        wait_for("Search blocks", False)
        send("n")
        wait_for("OUTPUT 1/7")
        wait_for("1/2 matches")
        send("N")
        wait_for("OUTPUT 5/7")
        wait_for("2/2 matches")
        send(":")
        wait_for("Search blocks")
        send("C-u", "OLD_ASSIST")
        wait_for("OUTPUT 3/7")
        wait_for(": OLD_ASSIST")
        send("Escape")
        wait_for("Search blocks", False)
        wait_for("1/1 matches", False)
        wait_for("OUTPUT 3/7")
        send("[")
        send("S-Right")
        wait_for("OUTPUT 5/7")
        send("Down", "Down")
        wait_for("OUTPUT 7/7")
        wait_for("bash printf newturn")
        wait_for("NEW_TURN_LINE_00", False)
        # Repeated collapse/expand keys are one-way; changed selection is the input barrier.
        send("[", "Up")
        wait_for("OUTPUT 6/7")
        send("Down")
        wait_for("OUTPUT 7/7")
        wait_for("NEW_TURN_LINE_00", False)
        send("]")
        wait_for("NEW_TURN_LINE_07")
        send("]", "Up")
        wait_for("OUTPUT 6/7")
        send("Down")
        wait_for("OUTPUT 7/7")
        wait_for("NEW_TURN_LINE_07")
        # Expand-all also opens the older thinking and tool blocks, leaving text selectable.
        send("Home", "Down")
        wait_for("OUTPUT 2/7")
        wait_for("THINK_OLD")
        send("Down", "Down")
        wait_for("OUTPUT 4/7")
        wait_for("OLD_TURN_LINE_00")
        send("[")
        wait_for("OLD_TURN_LINE_00", False)
        wait_for("THINK_OLD", False)
        wait_for("bash printf oldturn")
        wait_for("NEW_TURN_LINE_00", False)
        tmux("set-option", "-t", "check", "remain-on-exit", "on")
        send("Escape")
        wait_for("OUTPUT", False)
        send("/new", "Enter")
        wait_for("NEW_TURN_TEXT", False)
        send("/session", "Enter")
        wait_for("Session Info")
        # A file-gated local provider drives real agent_start/stream/settle events, no network/model.
        tmux("kill-session", "-t", "check")
        fixture = Path(tmp, "stream-fixture.ts")
        fixture.write_text('''
import { existsSync, unlinkSync, writeFileSync } from "node:fs";
import { createAssistantMessageEventStream } from "@earendil-works/pi-ai";
export default function(pi) {
  const flag = name => `${process.env.PI_CODING_AGENT_DIR}/${name}`;
  const wait = async name => {
    while (!existsSync(flag(name))) await new Promise(resolve => setTimeout(resolve, 25));
    unlinkSync(flag(name));
  };
  let toolReply = false;
  pi.registerProvider("build-ui-test", {
    api: "build-ui-test", apiKey: "fixture", baseUrl: "http://unused.invalid",
    models: [{ id: "stream", name: "stream", reasoning: false, input: ["text"],
      cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0 }, contextWindow: 128000, maxTokens: 4096 }],
    streamSimple(model) {
      const stream = createAssistantMessageEventStream();
      const message = { role: "assistant", api: model.api, provider: model.provider, model: model.id,
        content: [{ type: "text", text: "" }], stopReason: "stop", timestamp: Date.now(),
        usage: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
          cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } } };
      if (existsSync(flag("tool-run")) || toolReply) {
        const tool = !toolReply;
        toolReply = tool;
        if (tool) unlinkSync(flag("tool-run"));
        message.content = tool
          ? [{ type: "toolCall", id: "fold-tool", name: "bash", arguments: {
              command: "printf 'SECOND_TOOL_BODY\\\\nS2\\\\nS3\\\\nS4\\\\nS5\\\\nS6\\\\nS7\\\\nS8\\\\nS9\\\\nS10\\\\n'" } }]
          : [{ type: "text", text: "FOLD_TOOL_DONE" }];
        message.stopReason = tool ? "toolUse" : "stop";
        queueMicrotask(() => {
          stream.push({ type: "start", partial: message });
          stream.push({ type: "done", reason: message.stopReason, message });
          stream.end();
        });
        return stream;
      }
      void (async () => {
        stream.push({ type: "start", partial: message });
        stream.push({ type: "text_start", contentIndex: 0, partial: message });
        for (let step = 1; step <= 2; step++) {
          await wait(`step-${step}`);
          const delta = Array.from({ length: 40 }, (_, i) => `STREAM_LINE_${step}_${i}\\n`).join("");
          message.content[0].text += delta;
          stream.push({ type: "text_delta", contentIndex: 0, delta, partial: message });
          writeFileSync(flag(`streamed-${step}`), "ready");
        }
        await wait("finish");
        stream.push({ type: "text_end", contentIndex: 0, content: message.content[0].text, partial: message });
        stream.push({ type: "done", reason: "stop", message });
        stream.end();
      })();
      return stream;
    },
  });
  let timer, settled = 0;
  pi.on("session_start", () => { timer = setInterval(() => {
    if (existsSync(flag("start-run"))) {
      unlinkSync(flag("start-run"));
      pi.sendUserMessage("STREAM_USER");
    }
  }, 25); });
  pi.on("agent_settled", () => writeFileSync(flag(`settled-${++settled}`), "ready"));
  pi.on("session_shutdown", () => clearInterval(timer));
}
''')
        stream_command = command.copy()
        stream_command[stream_command.index("--model") + 1] = "build-ui-test/stream"
        stream_command += ["-e", str(fixture)]
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "30", "-c", tmp, shlex.join(stream_command))
        ensure_output("OUTPUT 7/7")
        send("Home")
        wait_for("OUTPUT 1/7")
        Path(tmp, "start-run").touch()
        Path(tmp, "step-1").touch()
        wait_for("OUTPUT 1/9")
        send("Down")
        wait_for("OUTPUT 2/9")
        send("Home")
        wait_for("OUTPUT 1/9")
        Path(tmp, "step-2").touch()
        wait_file("streamed-2")
        send("y")
        screen = wait_for("Copied block")
        assert clipboard.read_text() == "USER_OLD"
        assert "USER_OLD" in screen and "STREAM_LINE_2_39" not in screen, screen
        Path(tmp, "finish").touch()
        wait_file("settled-1")
        send("Up")  # Post-settle input/render barrier; Up at the first block must stay there.
        wait_for("Copied block", False)
        wait_for("OUTPUT 1/9")  # Empty-editor auto-enter must not toggle/reselect existing selection.
        # Esc and actual typing can still leave selection during a live run.
        for run, key in ((2, "Escape"), (3, "GENERATION_DRAFT")):
            if run == 3:
                ensure_output("OUTPUT 11/11")
                send("Home")
                wait_for("OUTPUT 1/11")
            Path(tmp, "start-run").touch()
            Path(tmp, "step-1").touch()
            wait_for(f"OUTPUT 1/{7 + 2 * run}")
            send(key)
            wait_for("OUTPUT", False)
            if key != "Escape":
                wait_for("GENERATION_DRAFT")
            Path(tmp, "step-2").touch()
            Path(tmp, "finish").touch()
            wait_file(f"settled-{run}")
            if key != "Escape":
                wait_for("OUTPUT", False)
                wait_for("GENERATION_DRAFT")
        # Selection is also reachable while the agent streams, not only while idle.
        Path(tmp, "start-run").touch()
        Path(tmp, "step-1").touch()
        wait_file("streamed-1")
        assert "OUTPUT" not in tmux("capture-pane", "-p", "-t", "check")
        send("M-o")
        live = wait_for("OUTPUT")
        assert "Wait for output to finish" not in live, live
        send("M-o")
        wait_for("OUTPUT", False)
        Path(tmp, "step-2").touch()
        Path(tmp, "finish").touch()
        wait_file("settled-4")
        send("C-u")
        ensure_output()
        send("[", "Escape")
        wait_for("OUTPUT", False)
        tmux("resize-window", "-t", "check", "-x", "110", "-y", "42")
        Path(tmp, "tool-run").touch()
        send("TOOL_USER", "Enter")
        wait_file("settled-5")
        frame = wait_for("FOLD_TOOL_DONE")
        body = [line.rstrip(" │┃").strip() for line in frame.splitlines()]
        assert all(line in body for line in ["SECOND_TOOL_BODY", *[f"S{i}" for i in range(2, 11)]]), frame
        assert "OLD_TURN_LINE_00" not in frame and "NEW_TURN_LINE_00" not in frame, frame
        print("PASS: restored native preview and new tool fully expanded after collapse-all and agent settle", flush=True)
        print("PASS: native navigation, selection page/copy/quote/click, generation retention, terminal events, Unicode/paste, line+selection copy, patch copy, live literal search/highlight, clipboard failure, edit diff, historical data, resize, draft protection, reload, live selection entry", flush=True)
        tmux("kill-session", "-t", "check")
        # Shortcut keys come from <agent-dir>/build-ui.json, which a first load generates.
        session.write_text("".join(json.dumps(entry) + "\n" for entry in entries))
        shortcut_file = Path(tmp, "build-ui.json")
        shortcut_file.unlink(missing_ok=True)
        tmux("new-session", "-d", "-s", "check", "-x", "100", "-y", "30", "-c", tmp, shlex.join(command))
        wait_for("Alt+K actions")
        assert shortcut_file.exists(), "a missing build-ui.json must be generated on load"
        generated = json.loads(re.sub(r"^\s*//.*$", "", shortcut_file.read_text(), flags=re.M))
        assert set(generated) == {"quickActions", "selectOutput"}, generated
        send("M-k")
        wait_for("Quick actions")
        send("Escape")
        wait_for("Quick actions", False)
        # A rebind replaces the default key: the old one must stop matching after /reload.
        shortcut_file.write_text(json.dumps({"quickActions": "alt+j", "selectOutput": "alt+g"}))
        send("/reload", "Enter")
        wait_for("Alt+J actions")
        wait_for("Alt+K actions", False)
        send("Escape")  # A settled empty draft enters selection; the editor hint needs the editor.
        wait_for("OUTPUT", False)
        wait_for("Alt+J actions · Alt+G select output")
        send("M-k")
        time.sleep(.5)
        assert "Quick actions" not in tmux("capture-pane", "-p", "-t", "check")
        send("M-o")
        time.sleep(.5)
        assert "OUTPUT" not in tmux("capture-pane", "-p", "-t", "check")
        send("M-j")
        wait_for("Quick actions")
        send("Escape")
        wait_for("Quick actions", False)
        send("M-g")
        wait_for("OUTPUT")
        send("Escape")
        wait_for("OUTPUT", False)
        print("PASS: build-ui.json generates on first load, rebinds both shortcuts, and /reload applies it", flush=True)
    finally:
        subprocess.run(["tmux", "-S", socket, "kill-server"], check=False, capture_output=True)
