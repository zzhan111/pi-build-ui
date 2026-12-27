<div align="center">

# pi-build-ui

**A compact, keyboard-first TUI for [pi](https://pi.dev), inspired by the interaction design of Grok Build.**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

English · [中文](README.zh-CN.md)

</div>

<!-- TODO: GIF of Alt+O browsing output, opening a diff, quoting a line into the draft -->

pi-build-ui borrows the interaction ideas of [Grok Build's TUI](https://github.com/xai-org/grok-build): a compact input box, one quick-action menu, low-saturation panels, and output you can browse block by block. It is an independent pi extension, not affiliated with xAI, and it keeps everything pi already does: scrolling, mouse selection, input history, IME, paste, `/` and `@` completion, cancel, and the native status bar.

## Install

```bash
pi install git:github.com/zzhan111/pi-build-ui
```

Then `/reload` and pick the `build` theme in `/settings` (a `build-purple` variant is included).

## Keys

| Key | Action |
|---|---|
| `Alt+K` or `/ui` | Quick-action menu (commands are filled into the input box, never run until you press Enter) |
| `Alt+O` | Browse output: select messages, tool results, thinking and shell blocks one by one |
| `↑` `↓` / `PgUp` `PgDn` / `Home` `End` | Move between blocks |
| `←` `→` | Fold or unfold a tool result, file edit, shell output or thinking block |
| `[` / `]` | Fold all / unfold all |
| `Shift+←` `Shift+→` | Jump to the previous / next user message |
| `Enter` | Open the full text, or the saved diff of an `edit` |
| `y` | Copy the block |
| `p` | Append the block (or selected lines) to your draft |
| `:` | Search blocks (or search inside the reader) |
| `V` | Multi-line selection in the reader |
| `o` | Load the full output from disk when a block was truncated |
| `Esc` | Step back: reader → block selection → input box |

Double-click a message to open it in the reader. When a turn ends and the input box is empty, block selection starts by itself; typing anything returns to the input box.

Rebind `Alt+K` and `Alt+O` in `~/.pi/agent/build-ui.json` (created with comments on first load), then `/reload`.

## Compatibility

Tested on pi 1.5.0. Output browsing decorates pi's own layout while it is active and restores it on exit, so a pi upgrade that changes the internal layout may need an update here.

## Works with

- [pi-session-dashboard](https://github.com/zzhan111/pi-session-dashboard): `/dashboard` appears in the `Alt+K` menu.

## Development

```bash
npm test                       # unit tests
python3 test/check-build-ui.py # real pi + tmux check, no model calls
```

Full notes (Chinese): [docs/build-ui.zh-CN.md](docs/build-ui.zh-CN.md).

## License

MIT
