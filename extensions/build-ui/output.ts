import { readFileSync } from "node:fs";
import { copyToClipboard, generateUnifiedPatch, type ExtensionContext } from "@earendil-works/pi-coding-agent";
import {
	Input, isKeyRelease, matchesKey,
	sliceByColumn, stripTerminalSequences, Text, truncateToWidth, visibleWidth, type Component,
} from "@earendil-works/pi-tui";

export type OutputView = {
	title: string;
	/** Plain text used when no native component is rendered. */
	text: string;
	/** Native component to render (keeps colors/highlighting of the original block). */
	component?: Component;
	/** Saved unified patch of an edit block; its presence marks diff mode. */
	patch?: string;
	/** File path used for patch headers when copying a selection. */
	path?: string;
	/** Full-output file path when the block was truncated before display. */
	fullOutputPath?: string;
	/** Insert text into the main prompt (quote), leaving the reader. */
	quote?: (text: string) => void;
};

// Same encoding as pi's own diff renderer: "<tag><line number> <content>" with leading padding.
const DIFF_LINE = /^\s*([+-\s])(\s*\d*)\s(.*)$/;

type DiffRow = { tag: string; lo: number; ln: number; text: string };

function parseDiffRow(line: string): DiffRow | undefined {
	const match = DIFF_LINE.exec(line);
	if (!match) return undefined;
	const [, tag, number, text] = match;
	if (!text) return undefined; // Blank rows keep no diff content.
	// Native diff rows are padded to the terminal width to paint the change background,
	// so trailing padding is indistinguishable from real trailing whitespace here.
	const content = text.trimEnd();
	if (!content || content.startsWith("...")) return undefined; // Context-ellipsis separators.
	const lineNumber = Number.parseInt(number.trim(), 10) || 0;
	return { tag, lo: tag === "+" ? 0 : lineNumber, ln: tag === "-" ? 0 : lineNumber, text: content };
}

/**
 * Build a patch for the selected rendered diff rows with pi's own generator, so headers,
 * hunk syntax and line endings match the stored patch instead of a hand-written template.
 */
function patchFromRange(path: string, lines: string[], rows: number[]): string | undefined {
	const entries = rows.map(row => lines[row]).map(parseDiffRow).filter((row): row is DiffRow => !!row);
	// A hunk needs a change; a context-only selection has nothing to copy.
	if (!entries.some(entry => entry.tag === "+" || entry.tag === "-")) return undefined;
	const oldText = entries.filter(entry => entry.tag !== "+").map(entry => `${entry.text}\n`).join("");
	const newText = entries.filter(entry => entry.tag !== "-").map(entry => `${entry.text}\n`).join("");
	const patch = generateUnifiedPatch(path, oldText, newText);
	// The generator numbers hunks from 1 and takes no offset, so shift them onto the rows
	// the selection came from; a patch that reads like the displayed diff stays applicable.
	const oldOffset = (entries.find(entry => entry.tag !== "+")?.lo || 1) - 1;
	const newOffset = (entries.find(entry => entry.tag !== "-")?.ln || 1) - 1;
	return patch.replace(/^@@ -(\d+),(\d+) \+(\d+),(\d+) @@$/gm, (_all, o, oc, n, nc) =>
		`@@ -${Number(o) + oldOffset},${oc} +${Number(n) + newOffset},${nc} @@`);
}

// Shared by transcript and reader searches; Input owns editing, cursor placement and IME.
export function renderSearchBox(input: Input, width: number, title: string, info: string,
	theme: ExtensionContext["ui"]["theme"], help: string): string[] {
	if (width < 6) return input.render(width);
	const inner = width - 2;
	const border = (left: string, label: string, right: string) => {
		const text = truncateToWidth(`─ ${label} `, inner, "");
		return theme.fg("accent", left + text + "─".repeat(Math.max(0, inner - visibleWidth(text))) + right);
	};
	const field = input.render(width - 4)[0];
	return [border("╭", `${title} · ${info}`, "╮"),
		theme.fg("accent", "│ ") + field + " ".repeat(Math.max(0, width - 4 - visibleWidth(field))) + theme.fg("accent", " │"),
		border("╰", help, "╯")];
}

export async function viewFullOutput(ctx: ExtensionContext, view: OutputView, onClose: () => void) {
	const fallback = stripTerminalSequences(view.text).replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/g, "");
	await ctx.ui.custom<void>((tui, theme, keybindings, done) => {
		let content = view.component ?? new Text(fallback, 0, 0);
		const blockContent = content;
		let showingFull = false;
		const search = new Input({ prompt: ": ", placeholder: "Search keyword" });
		let searching = false, focused = false, disposed = false, copying = false;
		let offset = 0, selected = -1, anchor = -1, followingEnd = false;
		let lines: string[] = [], plain: string[] = [];
		let hits: { row: number; start: number; end: number }[] = [];
		let query = "", hit = -1, searchAnchor = 0, cachedWidth = -1;
		let notice = "";

		const selection = () => anchor < 0 ? [] : Array.from(
			{ length: Math.abs(selected - anchor) + 1 },
			(_, index) => Math.min(anchor, selected) + index,
		);
		const selectedText = (rows: number[]) => (rows.length
			? rows.map(row => plain[row].trimEnd()).join("\n")
			: selected >= 0 && selected < plain.length ? plain[selected].trimEnd() : "");
		// ponytail: search/copy displayed rows; source-line mapping if soft-wrap reconstruction is needed.
		function find() {
			hits = [];
			query = search.getValue();
			if (query) {
				const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
				plain.forEach((line, row) => {
					for (const match of line.matchAll(pattern)) hits.push({ row, start: match.index!, end: match.index! + match[0].length });
				});
			}
			hit = hits.findIndex(match => match.row >= searchAnchor);
			if (hit < 0 && hits.length) hit = 0;
			if (hit >= 0) { selected = hits[hit].row; followingEnd = false; }
		}
		function nextMatch(direction: number) {
			if (!hits.length) return;
			hit = hit < 0 ? (direction > 0 ? 0 : hits.length - 1) : (hit + direction + hits.length) % hits.length;
			selected = hits[hit].row;
			followingEnd = false;
		}
		function copy() {
			const rows = selection();
			let body: string | undefined;
			let label: string;
			if (view.patch) {
				// Diff readers copy the saved patch; a selection narrows it to those hunks.
				body = rows.length ? patchFromRange(view.path ?? "unknown", plain, rows) : view.patch;
				if (rows.length && body === undefined) { notice = "Selection has no diff lines"; tui.requestRender(); return; }
				label = rows.length ? `patch (${rows.length} lines)` : `patch (${view.patch.trimEnd().split("\n").length} lines)`;
			} else if (rows.length) {
				body = rows.map(row => plain[row].trimEnd()).join("\n");
				label = `${rows.length} line${rows.length === 1 ? "" : "s"}`;
			} else {
				if (selected < 0 || selected >= plain.length) return;
				body = plain[selected].trimEnd();
				label = `line ${selected + 1}`;
			}
			copying = true;
			void copyToClipboard(body)
				.then(() => { notice = `Copied ${label}`; })
				.catch(error => { notice = `Copy failed: ${String(error)}`; })
				.finally(() => { copying = false; if (!disposed) tui.requestRender(); });
		}
		function toggleFull() {
			if (showingFull) {
				content = blockContent;
				showingFull = false;
				notice = "Back to block output";
			} else {
				try {
					const text = stripTerminalSequences(readFileSync(view.fullOutputPath!, "utf8"))
						.replace(/[\x00-\x08\x0b-\x1f\x7f-\x9f]/g, "");
					content = new Text(text, 0, 0);
					showingFull = true;
					notice = `Loaded full output (${view.fullOutputPath})`;
				} catch (error) {
					notice = `Could not read full output: ${String(error)}`;
					tui.requestRender();
					return;
				}
			}
			// The visible row set changed, so every row-based state resets.
			selected = 0; anchor = -1; offset = 0; followingEnd = false;
			query = ""; hits = []; hit = -1; search.setValue("");
			cachedWidth = -1;
			tui.requestRender();
		}
		const closeSearch = () => { searching = false; search.focused = false; };
		search.onSubmit = closeSearch;
		search.onEscape = closeSearch;

		return {
			get focused() { return focused; },
			set focused(value: boolean) { focused = value; search.focused = value && searching; },
			dispose() { disposed = true; onClose(); },
			invalidate() { content.invalidate(); cachedWidth = -1; },
			handleInput(data: string) {
				if (isKeyRelease(data)) return;
				notice = "";
				if (searching) {
					if (matchesKey(data, "up") || matchesKey(data, "down")) nextMatch(matchesKey(data, "up") ? -1 : 1);
					else {
						search.handleInput(data);
						if (search.getValue() !== query) find();
					}
				} else if (keybindings.matches(data, "tui.select.cancel")) {
					// Esc clears a selection first, then leaves the reader.
					if (anchor >= 0) anchor = -1;
					else { onClose(); done(); return; }
				} else if (matchesKey(data, "v") || matchesKey(data, "shift+v")) {
					// Terminals report Shift+V as an uppercase char or a shifted CSI-u key, never as bare "v".
					anchor = anchor >= 0 ? -1 : selected;
				} else if (matchesKey(data, ":") || matchesKey(data, "shift+;")) {
					anchor = -1; searching = true; search.focused = focused; searchAnchor = selected;
				} else if (matchesKey(data, "n") || matchesKey(data, "shift+n")) {
					nextMatch(matchesKey(data, "n") ? 1 : -1);
				} else if (matchesKey(data, "o") && view.fullOutputPath) {
					// Truncated blocks keep their complete text on disk; read it on demand.
					toggleFull();
				} else if (matchesKey(data, "p") && view.quote) {
					// Quote back to the prompt, like grok's viewers do.
					const text = selectedText(selection());
					if (text) { view.quote(text); onClose(); done(); return; }
				} else if (keybindings.matches(data, "tui.select.confirm")) {
					if (!copying) copy();
				} else {
					const page = Math.max(1, tui.terminal.rows - 4);
					followingEnd = matchesKey(data, "end");
					if (matchesKey(data, "up")) selected--;
					else if (matchesKey(data, "down")) selected++;
					else if (matchesKey(data, "pageUp")) selected -= page;
					else if (matchesKey(data, "pageDown")) selected += page;
					else if (matchesKey(data, "home")) selected = 0;
					else if (matchesKey(data, "end")) selected = lines.length - 1;
					selected = Math.max(0, Math.min(selected, lines.length - 1));
					hit = hits.findIndex(match => match.row === selected);
				}
				tui.requestRender();
			},
			render(width: number): string[] {
				const height = Math.max(1, tui.terminal.rows - (searching ? 6 : 4));
				const gutter = width > 2 ? 2 : 0;
				const contentWidth = width - gutter;
				// The gutter is visual only: copying, quoting and diff parsing use undecorated rows.
				// Markdown margins every message line by two cells; the reader's text drops that margin.
				const margin = view.component?.constructor.name === "Markdown" ? 2 : 0;
				lines = content.render(contentWidth);
				plain = lines.map(line => {
					const text = stripTerminalSequences(line);
					return margin && text.startsWith("  ") ? text.slice(margin) : text;
				});
				if (selected < 0) selected = Math.max(0, plain.findIndex(line => line.trim()));
				if (width !== cachedWidth) {
					cachedWidth = width;
					if (query) { searchAnchor = selected; find(); }
				}
				selected = Math.max(0, Math.min(followingEnd ? lines.length - 1 : selected, lines.length - 1));
				offset = Math.max(0, Math.min(offset, lines.length - height));
				if (selected < offset) offset = selected;
				if (selected >= offset + height) offset = selected - height + 1;
				const selectedRows = new Set(selection());
				const body = lines.slice(offset, offset + height).map((line, index) => {
					const row = offset + index;
					let painted = "", column = 0;
					for (const match of hits.filter(match => match.row === row)) {
						const start = visibleWidth(plain[row].slice(0, match.start));
						const end = visibleWidth(plain[row].slice(0, match.end));
						painted += sliceByColumn(line, column, start - column)
							+ theme.style(plain[row].slice(match.start, match.end), { fg: "searchMatchText", bg: "searchMatchBg", inverse: true });
						column = end;
					}
					painted += sliceByColumn(line, column, contentWidth - column);
					const marker = row === selected ? "›" : selectedRows.has(row) ? "│" : " ";
					return (gutter ? theme.fg("accent", marker) + " " : "") + painted;
				});
				const safeTitle = stripTerminalSequences(view.title).replace(/[\x00-\x1f\x7f-\x9f]/g, " ");
				const matchInfo = query ? ` · ${hit + 1}/${hits.length} matches` : "";
				const selectedInfo = anchor >= 0 ? ` · selected ${selection().length} line${selection().length === 1 ? "" : "s"}` : "";
				const primary = `Enter copy${view.quote ? " · p quote" : ""}`;
				const controls = anchor >= 0 ? "Esc/V clear · ↑↓ extend"
					: `↑↓ move · V select${view.fullOutputPath ? " · o full" : ""} · : search · n/N next · Esc back`;
				const fullInfo = view.fullOutputPath
					? showingFull ? "full output · o back" : `o full: ${stripTerminalSequences(view.fullOutputPath)}` : "";
				const info = `Line ${selected + 1}/${lines.length}${selectedInfo}${matchInfo} · ${controls}`;
				const hint = searching ? `Line ${selected + 1}/${lines.length}` : `${primary} · ${info}`;
				const searchRows = searching ? renderSearchBox(search, width, "Search lines", `${hit + 1}/${hits.length} matches`,
					theme, "↑↓ · Enter/Esc return") : [theme.fg("muted", query ? `Search: ${query}` : "")];
				return [theme.fg("accent", safeTitle), ...searchRows,
					...body, ...Array(Math.max(0, height - body.length)).fill(""), theme.fg("muted", notice || fullInfo),
					theme.fg("muted", hint),
				].map(line => truncateToWidth(line, width));
			},
		};
	}, { overlay: true, overlayOptions: { width: "100%", maxHeight: "100%", anchor: "top-left", margin: 0 } });
}
