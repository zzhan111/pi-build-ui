import { CustomEditor, getAgentDir, type ExtensionAPI, type ExtensionContext } from "@earendil-works/pi-coding-agent";
import { truncateToWidth, visibleWidth, type KeyId } from "@earendil-works/pi-tui";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { createOutputNavigation } from "./build-ui/navigation.ts";
import { isKeyId } from "./shared/keys.ts";

type Shortcut = "quickActions" | "selectOutput";
// These two keys are rarely rebound, so a local file is the whole settings surface.
const SHORTCUT_FILE = join(getAgentDir(), "build-ui.json");
const SHORTCUT_DEFAULTS: Record<Shortcut, KeyId> = { quickActions: "alt+k", selectOutput: "alt+o" };
const SHORTCUT_TEMPLATE = `{
  // Rebind the two shortcuts here. Names match pi keybindings.json: alt+k, ctrl+shift+o.
  // Run /reload after editing; delete a line to keep its default. A key pi already binds
  // (for example alt+p) is skipped with a warning.
  "quickActions": "alt+k",
  "selectOutput": "alt+o"
}
`;

export function loadShortcuts(file = SHORTCUT_FILE): { keys: Record<Shortcut, KeyId>; problem?: string } {
	const keys = { ...SHORTCUT_DEFAULTS };
	try {
		if (!existsSync(file)) {
			writeFileSync(file, SHORTCUT_TEMPLATE);
			return { keys };
		}
		// The file carries its instructions as comments; strict JSON stays valid too.
		const parsed = JSON.parse(readFileSync(file, "utf8").replace(/^\s*\/\/.*$/gm, "")) as Record<string, unknown>;
		for (const name of Object.keys(SHORTCUT_DEFAULTS) as Shortcut[]) {
			const value = parsed[name];
			if (value === undefined) continue;
			if (typeof value !== "string" || !value.trim()) throw new Error(`${name} must be a key name`);
			// An unknown name would be advertised in the hint line yet never fire.
			if (!isKeyId(value.trim())) throw new Error(`${name}: "${value.trim()}" is not a key name (e.g. alt+k, ctrl+shift+o)`);
			keys[name] = value.trim() as KeyId;
		}
		if (keys.quickActions === keys.selectOutput) throw new Error("quickActions and selectOutput must differ");
		return { keys };
	} catch (error) {
		return { keys: { ...SHORTCUT_DEFAULTS }, problem: `build-ui.json ignored: ${error instanceof Error ? error.message : String(error)}` };
	}
}
// Help and the hint line follow the config, so a rebound key is never advertised under its old name.
const keyLabel = (key: KeyId) => key.split("+")
	.map(part => part.length === 1 ? part.toUpperCase() : part[0].toUpperCase() + part.slice(1)).join("+");

// Borrow Grok's compact composer and discoverable actions, not its keybindings.
// Native editing, completion, cancellation, transcript and footer stay intact.
export default function (pi: ExtensionAPI) {
	let compact = true;
	const { keys, problem } = loadShortcuts();
	const quickActions = keyLabel(keys.quickActions);
	const selectOutput = keyLabel(keys.selectOutput);
	const navigation = createOutputNavigation(actions, keys);

	function apply(ctx: ExtensionContext) {
		const cwd = ctx.cwd;
		const uiTheme = ctx.ui.theme;
		ctx.ui.setWidget("build-ui", (tui, theme) => {
			navigation.attach(tui);
			return {
				dispose: navigation.dispose,
				invalidate() {},
				render: (width: number) => {
				navigation.settle(ctx);
				if (navigation.isSearching()) return [];
				const hint = navigation.isActive()
					? ` Enter full · p quote · ↑↓ select · ←→ fold · : search · ${quickActions} actions`
					: ` / commands · @ files · ! shell · ${quickActions} actions · ${selectOutput} select output`;
				return [truncateToWidth(theme.fg("muted", hint), width)];
			},
			};
		}, { placement: "belowEditor" });
		if (!compact) {
			ctx.ui.setHeader(undefined);
			ctx.ui.setEditorComponent(undefined);
			return;
		}

		ctx.ui.setHeader((_tui, theme) => ({
			invalidate() {},
			render: (width: number) => [truncateToWidth(
				theme.fg("accent", " π ") + theme.fg("text", "build") + theme.fg("muted", ` · ${cwd}`), width,
			)],
		}));
		ctx.ui.setEditorComponent((tui, theme, keybindings) => {
			class BuildEditor extends CustomEditor {
				render(width: number): string[] {
					const lines = super.render(width);
					const label = uiTheme.fg("accent", " π ") + uiTheme.fg("muted", "prompt ");
					// Only replace the top rule; bottom rows may contain completions.
					if (lines.length) lines[0] = truncateToWidth(
						label + this.borderColor("─".repeat(Math.max(0, width - visibleWidth(label)))), width,
					);
					return lines;
				}
			}
			return new BuildEditor(tui, theme, keybindings);
		});
	}

	async function actions(ctx: ExtensionContext, context: "output" | "search" = "output") {
		const commands = ["model", "settings", "session", "tree", "resume", "dashboard", "hotkeys"];
		const layout = compact ? "Use native layout" : "Use compact layout";
		const selected = await ctx.ui.select("Quick actions · Esc to return", [
			...commands.map((name) => `/${name}`), layout, "Browse output", "Shortcut help",
		]);
		if (!selected) return;
		if (selected === "Shortcut help") {
			await ctx.ui.select(`${context === "search" ? "Search" : "Output"} shortcuts · Esc to return`, context === "search" ? [
				"Letters (including n/N/y/p) · edit the query",
				"↑/↓ · previous/next match",
				"←/→ · collapse/expand the selected block",
				"Ctrl+B/F, Home/End · move the input cursor",
				"Ctrl+U · erase before the cursor",
				"Enter · keep query and return to block selection",
				"Esc / Ctrl+C · clear query and return to selection",
				`${selectOutput} · close search and return to editor`,
				`${quickActions} · quick actions`,
			] : [
				"↑/↓ · previous/next block",
				"←/→ · collapse/expand the selected block",
				"Enter / double-click · open the reader",
				": · search blocks",
				"PgUp/PgDn · jump selected blocks",
				"Home/End · first/last block",
				"Shift+←/→ · previous/next user message",
				"y · copy the whole block",
				"p · append the block to the draft (no submit)",
				"[ · collapse all; ] · expand all",
				"n/N · next/previous match after confirming search",
				`Esc / ${selectOutput} · return to editor`,
				`${quickActions} · quick actions`,
			]);
		} else if (selected === "Browse output") {
			navigation.toggle(ctx);
		} else if (selected === layout) {
			compact = !compact;
			apply(ctx);
		} else {
			// Stage, never auto-execute; don't overwrite an unfinished prompt silently.
			if (ctx.ui.getEditorText() && !(await ctx.ui.confirm("Replace draft?", "Your current prompt will be replaced by the selected command."))) return;
			ctx.ui.setEditorText(selected);
		}
	}

	pi.on("session_start", (_event, ctx) => {
		if (problem) ctx.ui.notify(problem, "warning");
		apply(ctx);
		navigation.schedule(ctx);
	});
	pi.on("agent_settled", (_event, ctx) => navigation.schedule(ctx));
	pi.on("session_shutdown", navigation.dispose);
	pi.on("session_before_switch", navigation.dispose);
	pi.on("session_before_tree", navigation.dispose);
	pi.on("session_before_compact", navigation.dispose);
	pi.registerCommand("ui", { description: "Quick actions and compact/native layout", handler: (_args, ctx) => actions(ctx) });
	pi.registerShortcut(keys.quickActions, { description: "Open quick actions", handler: actions });
	pi.registerShortcut(keys.selectOutput, { description: "Select native output blocks", handler: navigation.toggle });
}
