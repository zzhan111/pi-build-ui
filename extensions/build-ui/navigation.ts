import { copyToClipboard, type ExtensionContext, type Theme } from "@earendil-works/pi-coding-agent";
import {
	Container, decodeKittyPrintable,
	Input, isKeyRelease, matchesKey, parseKey, ScrollView,
	sliceByColumn, stripTerminalSequences, visibleWidth, type Component, type KeyId, type TUI,
} from "@earendil-works/pi-tui";
import { renderSearchBox, viewFullOutput } from "./output.ts";

type NativeNode = Component & {
	children?: NativeNode[];
	child?: NativeNode;
	lastMessage?: { content: { type: string; text?: string; thinking?: string }[] };
	thinkingVisibilityOverrides?: Map<number, boolean>;
	hideThinkingBlock?: boolean;
	updateContent?: (message: NonNullable<NativeNode["lastMessage"]>) => void;
	setExpanded?: (expanded: boolean) => void;
	outputPad?: number;
	setOutputPad?: (padding: number) => void;
	defaultTextStyle?: { bold?: boolean };
	toolName?: string;
	command?: string;
	args?: { path?: unknown; file_path?: unknown; command?: unknown };
	result?: {
		content: { type: string; text?: string }[];
		details?: { diff?: unknown; patch?: unknown; fullOutputPath?: unknown };
		isError?: boolean;
	};
	text?: string;
	getOutput?: () => string;
	message?: { customType: string; content: string | { type: string; text?: string }[] };
	render: (width: number) => string[];
	__buildFold?: (width: number) => string[];
};
type Fold = { set: (collapsed: boolean) => void };
type Block = {
	source: NativeNode; row: number; height: number; label: string; text: string; fold?: Fold;
	viewerTitle?: string; component?: Component; patch?: string; path?: string; fullOutputPath?: string;
};

function foldSummary(theme: Theme, node: NativeNode): string {
	const path = node.args?.path ?? node.args?.file_path;
	const command = typeof node.args?.command === "string" ? node.args.command : node.command;
	const name = node.toolName ?? (command ? "shell" : "output");
	const detail = typeof path === "string" ? path : command ?? "";
	return theme.fg("accent", "▸ ") + theme.fg("muted", `${name}${detail ? ` ${detail}` : ""}`.replace(/\s+/g, " "));
}
function renderFold(theme: Theme, node: NativeNode, expandUnfolded = true): Fold {
	return {
		set(collapsed: boolean) {
			if (collapsed) {
				node.setExpanded?.(false);
				if (node.__buildFold) return;
				const proto = Object.getPrototypeOf(node).render.bind(node);
				node.__buildFold = proto;
				node.render = () => [foldSummary(theme, node)];
			} else if (node.__buildFold || expandUnfolded) {
				if (node.__buildFold) {
					node.render = node.__buildFold;
					node.__buildFold = undefined;
				}
				node.setExpanded?.(true);
			}
			node.invalidate?.();
		},
	};
}
// Reuse the Markdown instance pi rendered, so the reader shows what the transcript shows.
function markdownChild(node: NativeNode): Component | undefined {
	if (node.child?.constructor.name === "Markdown") return node.child;
	for (const child of node.children ?? []) {
		if (child.constructor.name === "Markdown") return child;
		const nested = (child.children ?? []).find(inner => inner.constructor.name === "Markdown");
		if (nested) return nested;
	}
	return undefined;
}
function thinkingFold(node: NativeNode, runIndex: number): Fold {
	const overrides = node.thinkingVisibilityOverrides ??= new Map();
	return {
		set(collapsed: boolean) {
			if ((overrides.get(runIndex) ?? node.hideThinkingBlock ?? false) === collapsed) return;
			overrides.set(runIndex, collapsed);
			if (node.lastMessage) node.updateContent?.(node.lastMessage);
		},
	};
}

export function createOutputNavigation(onActions: (ctx: ExtensionContext, context: "output" | "search") => Promise<void>, keys: { quickActions: KeyId; selectOutput: KeyId }) {
	let tui: TUI | undefined;
	let cleanup: (() => void) | undefined;
	let finding = false;
	let detailOpen = false;
	let unsubscribePointer: (() => void) | undefined;
	let click: { source: NativeNode; text: string; x: number; y: number; top: number; width: number; height: number; time: number } | undefined;
	let pendingUntil = 0;
	let restoredSession: string | undefined;
	let expandLatest = false;
	let revealRow: number | undefined;
	let revealTries = 0;
	const stop = () => { click = undefined; cleanup?.(); cleanup = undefined; finding = false; };
	const roleCleanups = new Map<NativeNode, () => void>();
	let restoreBadgePaint: (() => void) | undefined;
	const dispose = () => {
		stop();
		unsubscribePointer?.();
		unsubscribePointer = undefined;
		click = undefined;
		for (const restore of roleCleanups.values()) restore();
		roleCleanups.clear();
		restoreBadgePaint?.();
		restoreBadgePaint = undefined;
	};

	function attach(value: TUI) {
		restoreBadgePaint?.();
		tui = value;
		const terminal = value.terminal, originalWrite = terminal.write;
		const frameStart = "\x1b[?2026h";
		const ui = value as unknown as { scrollToEndIndicatorRect?: { row: number } };
		let previousRow = ui.scrollToEndIndicatorRect?.row;
		const write = (data: string) => {
			if (data.startsWith(frameStart)) {
				const row = ui.scrollToEndIndicatorRect?.row;
				// Multiplexers can expose partial frames, so erase the old indicator before painting its new row.
				if (previousRow !== undefined && previousRow !== row && !data.includes("\x1b[2J")) {
					data = `${frameStart}\x1b[${previousRow + 1};1H\x1b[2K${data.slice(frameStart.length)}`;
				}
				previousRow = row;
			}
			originalWrite.call(terminal, data);
		};
		terminal.write = write;
		restoreBadgePaint = () => { if (terminal.write === write) terminal.write = originalWrite; };
	}

	function parts() {
		const root = (tui as unknown as { layoutRoot?: Container })?.layoutRoot;
		const scroll = root?.children?.[0];
		const document = scroll instanceof ScrollView ? scroll.children[0] : undefined;
		if (!tui || !(scroll instanceof ScrollView) || !(document instanceof Container)) return;
		return { ui: tui, scroll, document };
	}
	function styleRoles(ctx: ExtensionContext) {
		const found = parts();
		if (!found) return;
		let changed = false;
		const walk = (node: NativeNode) => {
			const name = node.constructor.name;
			if (name !== "UserMessageComponent" && name !== "AssistantMessageComponent") {
				for (const child of node.children ?? []) walk(child);
				return;
			}
			if (roleCleanups.has(node)) return;
			const original = node.render, padding = node.outputPad ?? 1, user = name === "UserMessageComponent";
			// Colors come from the active theme, so a theme change keeps both roles in palette.
			const dot = ctx.ui.theme.fg(user ? "accent" : "muted", "●");
			const render = (width: number) => {
				// Native padding reserves room for the dot; both roles keep the same text baseline.
				if (node.outputPad !== 2) node.setOutputPad?.(2);
				if (user) {
					const markdown = node.children?.[0];
					if (markdown?.defaultTextStyle && !markdown.defaultTextStyle.bold) {
						markdown.defaultTextStyle.bold = true;
						markdown.invalidate?.();
					}
				}
				const children = user ? node.children ?? [] : node.children?.[0]?.children ?? [];
				const lines = [...original.call(node, width)];
				let row = 0;
				for (const child of children) {
					const part = child.render(width);
					if (child.constructor.name === "Markdown") {
						const first = part.findIndex(line => stripTerminalSequences(line).trim() && !/\x1b(?:_G|\]1337;File=)/.test(line));
						// Replace only the two leading padding cells, keeping OSC-133 markers and the
						// user message background, which starts the line before that padding.
						if (first >= 0) lines[row + first] = lines[row + first]
							.replace(/^((?:\x1b\]133;[ABC]\x07)*(?:\x1b\[[0-9;]*m)*)  /, `$1${dot} `);
					}
					row += part.length;
				}
				return lines;
			};
			node.render = render;
			roleCleanups.set(node, () => {
				if (node.render === render) node.render = original;
				node.setOutputPad?.(padding);
			});
			changed = true;
		};
		walk(found.document as NativeNode);
		if (changed) found.ui.requestRender();
	}
	// Collapse tools, edits, shell output and thinking from earlier turns. The latest turn stays open.
	function collapseOlder(ctx: ExtensionContext): boolean {
		const found = parts();
		if (!found) return false;
		const folds: Fold[] = [];
		let latest = 0;
		let saw = false;
		const walk = (node: NativeNode) => {
			const name = node.constructor.name;
			if (name === "UserMessageComponent") { saw = true; latest = folds.length; return; }
			if (name === "AssistantMessageComponent") {
				saw = true;
				const thoughts = node.lastMessage?.content.filter(c => c.type === "thinking" && c.thinking?.trim()) ?? [];
				let thought = 0;
				for (const child of node.children?.[0]?.children ?? []) {
					if (child.constructor.name === "MouseRegion" && thoughts[thought]?.thinking) folds.push(thinkingFold(node, thought++));
				}
				return;
			}
			if (name === "ToolExecutionComponent" || name === "BashExecutionComponent") {
				saw = true;
				folds.push(renderFold(ctx.ui.theme, node, expandLatest));
				return;
			}
			for (const child of node.children ?? []) walk(child);
		};
		walk(found.document as NativeNode);
		if (!saw) return false;
		folds.forEach((fold, index) => fold.set(index < latest));
		found.document.invalidate?.();
		found.ui.requestRender();
		return true;
	}
	function settle(ctx: ExtensionContext) {
		styleRoles(ctx);
		if (!unsubscribePointer && tui) {
			const pointerInput = (data: string) => {
				if (cleanup) return;
				const found = parts();
				if (!found || detailOpen || finding || found.ui.hasOverlay() || !ctx.isIdle()) { click = undefined; return; }
				const focused = found.ui.getFocusedComponent();
				if (focused && !("getText" in focused)) { click = undefined; return; }
				const mouse = /^\x1b\[<(\d+);(\d+);(\d+)([Mm])$/.exec(data);
				if (!mouse) { click = undefined; return; }
				const button = Number(mouse[1]);
				if (button !== 0 || mouse[4] !== "M") {
					if (button !== 0 || mouse[4] !== "m") click = undefined;
					return;
				}
				const x = Number(mouse[2]) - 1, y = Number(mouse[3]) - 1;
				const row = pointerRow(found.ui, found.scroll, x, y);
				const blocks = scanBlocks(ctx, found.document, found.scroll.getContentWidth(found.ui.terminal.columns));
				const block = blocks.find(block => row >= block.row && row < block.row + block.height);
				if (block && doubleClick(block, found.scroll, found.ui, x, y)) {
					openBlock(ctx, block, `Full output · ${block.label}`);
					return { consume: true };
				}
			};
			unsubscribePointer = ctx.ui.onTerminalInput(pointerInput);
			const listeners = (tui as unknown as { inputListeners: Set<typeof pointerInput> }).inputListeners;
			const previous = [...listeners];
			listeners.clear();
			listeners.add(pointerInput);
			for (const listener of previous) listeners.add(listener);
		}
		if (revealRow !== undefined) {
			const found = parts();
			if (found) {
				// Suppressing follow at the very end would make pi paint its "jump to latest" badge.
				found.scroll.scrollTo(revealRow, {
					disableFollow: revealRow < Math.max(0, found.scroll.contentHeight - found.scroll.viewportHeight),
				});
				if (--revealTries <= 0) revealRow = undefined;
				found.ui.requestRender();
			}
		}
		if (!pendingUntil) return;
		if (!collapseOlder(ctx)) {
			if (Date.now() > pendingUntil) pendingUntil = 0;
			return;
		}
		pendingUntil = 0;
		// A draft keeps the cursor. Typing while selected already returns to the editor.
		if (!ctx.ui.getEditorText()) toggle(ctx, true);
	}
	function schedule(ctx: ExtensionContext) {
		const session = ctx.sessionManager.getSessionId();
		expandLatest = restoredSession === session;
		restoredSession = session;
		pendingUntil = Date.now() + 1500;
		settle(ctx);
	}

	function scanBlocks(ctx: ExtensionContext, document: Container, width: number): Block[] {
		const blocks: Block[] = [];
		function scan(node: NativeNode, row: number, width: number) {
			if (node.constructor.name === "UserMessageComponent") {
				const text = typeof node.text === "string" && node.text.trim() ? node.text
					: node.render(width).map(stripTerminalSequences).join("\n");
				const height = node.render(width).length;
				if (height) blocks.push({ source: node, row, height, label: "User", text,
					component: node.text?.trim() ? markdownChild(node) : node });
				return;
			}
			if (node.constructor.name === "AssistantMessageComponent") {
				const startRow = row, before = blocks.length;
				const texts = node.lastMessage?.content.filter(c => c.type === "text" && c.text?.trim()) ?? [];
				const thoughts = node.lastMessage?.content.filter(c => c.type === "thinking" && c.thinking?.trim()) ?? [];
				let index = 0, thought = 0;
				for (const child of node.children?.[0]?.children ?? []) {
					const height = child.render(width).length;
					if (child.constructor.name === "Markdown" && texts[index]?.text && height) {
						blocks.push({ source: node, row, height, label: "Assistant", text: texts[index++].text!, component: child });
					} else if (child.constructor.name === "MouseRegion" && thoughts[thought]?.thinking && height) {
						// pi 1.0.3 wraps each thinking run in a MouseRegion; the override map is the native toggle.
						blocks.push({ source: node,
							row, height, label: "Thinking", text: thoughts[thought].thinking!,
							component: markdownChild(child), fold: thinkingFold(node, thought++),
						});
					}
					row += height;
				}
				if (blocks.length === before) {
					const lines = node.render(width);
					if (lines.length) blocks.push({ source: node, row: startRow, height: lines.length, label: "Assistant",
						text: lines.map(stripTerminalSequences).join("\n"), component: node });
				}
				return;
			}
			if (node.constructor.name === "ToolExecutionComponent") {
				let text = node.result?.content.filter(c => c.type === "text").map(c => c.text ?? "").join("\n") ?? "";
				const height = node.render(width).length;
				const edit = node.toolName === "edit";
				const diff = node.result?.details?.diff;
				const hasDiff = edit && !node.result?.isError && typeof diff === "string" && !!diff.trim();
				const path = node.args?.path ?? node.args?.file_path;
				const filename = typeof path === "string" ? path : "unknown file";
				const viewerTitle = edit ? `Edit ${node.result?.isError ? "error" : hasDiff ? "diff" : "result"} · ${filename}` : undefined;
				if (edit && node.result && !hasDiff && !node.result.isError) text += "\n\nNo saved diff is available for this edit.";
				if (height) blocks.push({ source: node,
					row, height, label: `Tool · ${node.toolName}`, text, viewerTitle, fold: renderFold(ctx.ui.theme, node),
					// The native edit renderer already uses saved details.diff, including line numbers/colors.
					// Reuse it rather than recomputing history from the current file or inventing a diff parser.
					component: hasDiff || !text.trim() ? node : undefined,
					// Copy the saved unified patch; the display diff drops its headers.
					patch: hasDiff && typeof node.result?.details?.patch === "string" && node.result.details.patch.trim()
						? node.result.details.patch : undefined,
					path: hasDiff && typeof path === "string" ? path : undefined,
					// Truncated bash output keeps its complete text on disk; surface that path.
					fullOutputPath: typeof node.result?.details?.fullOutputPath === "string"
						? node.result.details.fullOutputPath : undefined,
				});
				return;
			}
			if (node.constructor.name === "BashExecutionComponent" || node.constructor.name === "CustomMessageComponent") {
				const content = node.message?.content;
				const text = node.getOutput?.() || (typeof content === "string" ? content : content?.filter(c => c.type === "text").map(c => c.text ?? "").join("\n"))
					|| node.render(width).map(stripTerminalSequences).join("\n");
				const height = node.render(width).length;
				if (text?.trim() && height) blocks.push({ source: node,
					row, height, label: node.message?.customType ?? "Shell", text, component: markdownChild(node),
					fold: node.constructor.name === "BashExecutionComponent" ? renderFold(ctx.ui.theme, node) : undefined,
				});
				return;
			}
			for (const child of node.children ?? []) {
				scan(child, row, width);
				row += child.render(width).length;
			}
		}
		scan(document as NativeNode, 0, width);
		return blocks;
	}

	function pointerRow(ui: TUI, scroll: ScrollView, x: number, y: number): number {
		type Box = { scrollView?: ScrollView; clip: { x: number; y: number; width: number; height: number }; children: Box[] };
		const native = ui as unknown as {
			currentLayout?: { root: Box };
			scrollToEndIndicatorRect?: { row: number; column: number; width: number };
		};
		const indicator = native.scrollToEndIndicatorRect;
		if (indicator && y === indicator.row && x >= indicator.column && x < indicator.column + indicator.width) return -1;
		const locate = (box: Box): Box | undefined => box.scrollView === scroll ? box : box.children.map(locate).find(Boolean);
		const clip = native.currentLayout && locate(native.currentLayout.root)?.clip;
		return clip && x >= clip.x && x < clip.x + clip.width && y >= clip.y && y < clip.y + clip.height
			? scroll.scrollTop + y - clip.y : -1;
	}
	function doubleClick(block: Block | undefined, scroll: ScrollView, ui: TUI, x: number, y: number): boolean {
		const previous = click;
		click = undefined;
		if (!block) return false;
		const time = performance.now(), width = ui.terminal.columns, height = ui.terminal.rows;
		if (previous && previous.source === block.source && previous.text === block.text
			&& previous.x === x && previous.y === y && previous.top === scroll.scrollTop
			&& previous.width === width && previous.height === height && time - previous.time <= 400) return true;
		click = { source: block.source, text: block.text, x, y, top: scroll.scrollTop, width, height, time };
		return false;
	}
	function openBlock(ctx: ExtensionContext, block: Block, title: string) {
		if (detailOpen) return;
		detailOpen = true;
		click = undefined;
		const component = block.component && block.source.__buildFold
			? { render: block.source.__buildFold, invalidate: () => block.source.invalidate?.() }
			: block.component;
		void viewFullOutput(ctx, {
			title: block.viewerTitle ?? title, text: block.text, component,
			patch: block.patch, path: block.path, fullOutputPath: block.fullOutputPath,
			quote: text => ctx.ui.setEditorText(ctx.ui.getEditorText() ? `${ctx.ui.getEditorText()}\n${text}` : text),
		}, () => { detailOpen = false; })
			.catch(error => ctx.ui.notify(String(error), "error"))
			.finally(() => { detailOpen = false; tui?.requestRender(); });
	}
	function toggle(ctx: ExtensionContext, quiet = false) {
		if (!quiet) pendingUntil = 0;
		if (cleanup) { if (!quiet) stop(); return; }

		// pi 1.0.3 adapter: internal layout root and message metadata are not public API.
		// Keep the native layout, renderers, editor and focus; only decorate its document.
		const root = (tui as unknown as { layoutRoot?: Container })?.layoutRoot;
		const scroll = root?.children?.[0];
		const document = scroll instanceof ScrollView ? scroll.children[0] : undefined;
		if (!tui || !(scroll instanceof ScrollView) || !(document instanceof Container)) {
			if (!quiet) ctx.ui.notify("Native output navigation requires the pi 1.0.3 fullscreen layout.", "warning");
			return;
		}
		const ui = tui;
		const originalRender = document.render;
		const originalMouse = document.handleMouse;
		const gutterWidth = (width: number) => width > 2 ? 2 : 0;
		const previousTop = scroll.scrollTop;
		const followed = scroll.isFollowingEnd;
		let blocks: Block[] = [];
		let selected = -1, hovered = -1, hoverWidth = -1;
		let status = "", notice = "";
		let stick = 4;
		let finishSearch: (() => void) | undefined;
		const find = new Input({ prompt: ": ", placeholder: "Search keyword" });

		const decoratedRender = (width: number) => {
			// Reserve a stable gutter for every block, so moving focus never shifts or clips text.
			if (hoverWidth !== width) { hovered = -1; hoverWidth = width; }
			const gutter = gutterWidth(width);
			const contentWidth = width - gutter;
			const lines = originalRender.call(document, contentWidth);
			blocks = scanBlocks(ctx, document, contentWidth);
			selected = Math.max(0, Math.min(selected < 0 ? blocks.length - 1 : selected, blocks.length - 1));
			const block = blocks[selected];
			const focusRow = block ? block.row + Math.max(0, lines.slice(block.row, block.row + block.height)
				.findIndex(line => stripTerminalSequences(line).trim())) : -1;
			if (block) {
				for (let row = block.row; row < block.row + block.height; row++) {
					let line = lines[row] ?? "";
					// Keep native colors/links/zone markers and leave inline graphics untouched.
					if (/\x1b(?:_G|\]1337;File=)/.test(line)) continue;
					const query = find.getValue();
					if (query) {
						const plain = stripTerminalSequences(line);
						const pattern = new RegExp(query.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"), "giu");
						let painted = "", column = 0;
						for (const match of plain.matchAll(pattern)) {
							const start = visibleWidth(plain.slice(0, match.index!));
							const end = start + visibleWidth(match[0]);
							painted += sliceByColumn(line, column, start - column)
								+ ctx.ui.theme.style(match[0], { fg: "searchMatchText", bg: "searchMatchBg", inverse: true });
							column = end;
						}
						line = painted + sliceByColumn(line, column, contentWidth - column);
					}
					lines[row] = line;
				}
			}
			if (stick > 0 && blocks[selected]) {
				stick--;
				revealAt(blocks[selected].row);
			}
			updateStatus();
			const hover = blocks[hovered];
			return gutter ? lines.map((line, row) => {
				if (/\x1b(?:_G|\]1337;File=)/.test(line)) return line;
				const selectedRow = block && row >= block.row && row < block.row + block.height;
				const hovering = hover && row >= hover.row && row < hover.row + hover.height;
				const marker = selectedRow ? ctx.ui.theme.fg("accent", row === focusRow ? "›" : "│")
					: hovering ? ctx.ui.theme.fg("dim", "│") : " ";
				return marker + " " + line;
			}) : lines;
		};
		const decoratedMouse: Container["handleMouse"] = event => {
			const gutter = gutterWidth(event.width);
			if (event.x < gutter) return undefined;
			return originalMouse.call(document, { ...event, x: event.x - gutter, width: event.width - gutter });
		};
		document.render = decoratedRender;
		document.handleMouse = decoratedMouse;
		function findMatches() {
			const query = find.getValue().toLowerCase();
			return query ? blocks.flatMap((block, index) => block.text.toLowerCase().includes(query) ? [index] : []) : [];
		}
		function matchInfo() {
			const found = findMatches();
			return `${found.indexOf(selected) + 1}/${found.length} matches`;
		}
		function updateStatus() {
			const findInfo = !finding && find.getValue() ? ` · ${matchInfo()}` : "";
			const next = `OUTPUT ${selected + 1}/${blocks.length}${findInfo}${notice ? ` · ${notice}` : ""}`;
			if (next !== status) { status = next; ctx.ui.setStatus("build-ui-nav", ctx.ui.theme.fg("accent", next)); }
		}
		// Scroll to an absolute row without falsely leaving follow mode at the very end.
		const revealAt = (row: number) => scroll.scrollTo(row, {
			disableFollow: row < Math.max(0, scroll.contentHeight - scroll.viewportHeight),
		});
		const redraw = () => {
			document.render(scroll.getContentWidth(ui.terminal.columns));
			const block = blocks[selected];
			if (block) revealAt(block.row);
			ui.requestRender();
		};
		const quote = (text: string) => ctx.ui.setEditorText(
			ctx.ui.getEditorText() ? `${ctx.ui.getEditorText()}\n${text}` : text,
		);
		function setHover(index: number) {
			if (hovered === index) return;
			hovered = index;
			ui.requestRender(); // Hover must never scroll to the keyboard selection or change focus.
		}
		function select(index: number) {
			selected = Math.max(0, Math.min(blocks.length - 1, index));
			stick = 0;
			// A fold's pending reveal must follow the selection; left alone, it scrolls back to the folded block.
			if (revealRow !== undefined) revealRow = blocks[selected]?.row;
		}
		function foldSelected(collapsed: boolean) {
			const fold = blocks[selected]?.fold;
			if (!fold) return;
			fold.set(collapsed);
			redraw();
			revealRow = blocks[selected]?.row;
			revealTries = 3;
		}
		function jumpFind(direction: number, preferCurrent = false) {
			const found = findMatches();
			if (!found.length) return;
			if (preferCurrent && found.includes(selected)) return;
			select(direction > 0
				? found.find(index => index > selected) ?? found[0]
				: [...found].reverse().find(index => index < selected) ?? found[found.length - 1]);
		}
		function jumpTurn(direction: number) {
			const turns = blocks.flatMap((block, index) => block.label === "User" ? [index] : []);
			const target = direction > 0
				? turns.find(index => index > selected)
				: [...turns].reverse().find(index => index < selected);
			if (target === undefined) return;
			select(target);
			redraw();
		}
		function openFind() {
			finding = true;
			void ctx.ui.custom<boolean>((_tui, theme, _keys, done) => {
				const close = (clear = false, showActions = false) => {
					if (clear) find.setValue("");
					finishSearch = undefined;
					finding = false;
					find.focused = false;
					done(showActions);
					redraw();
				};
				finishSearch = () => close(true);
				return {
					get focused() { return find.focused; },
					set focused(value: boolean) { find.focused = value; },
					invalidate() { find.invalidate(); },
					handleInput(data: string) {
						if (isKeyRelease(data)) return;
						if (matchesKey(data, keys.quickActions)) { close(false, true); return; }
						if (matchesKey(data, keys.selectOutput)) { close(); stop(); return; }
						if (matchesKey(data, "escape") || matchesKey(data, "ctrl+c")) { close(true); return; }
						if (matchesKey(data, "enter")) { close(); return; }
						if (matchesKey(data, "left") || matchesKey(data, "right")) {
							foldSelected(matchesKey(data, "left"));
							return;
						}
						if (matchesKey(data, "up") || matchesKey(data, "down")) jumpFind(matchesKey(data, "up") ? -1 : 1);
						else {
							const previous = find.getValue();
							find.handleInput(data);
							if (previous !== find.getValue()) jumpFind(1, true);
						}
						redraw();
					},
					render: (width: number) => renderSearchBox(find, width, "Search blocks",
						find.getValue() ? matchInfo() : "Type to search", theme,
						width >= 50 ? "↑↓ matches · ←→ fold · Enter keep · Esc clear" : "↑↓ ←→ · Enter · Esc"),
				};
			})
				.then(showActions => { if (showActions) { stop(); return onActions(ctx, "search"); } })
				.catch(error => {
					finding = false; finishSearch = undefined; find.focused = false;
					ctx.ui.notify(String(error), "error");
				})
				.finally(() => { if (document.render === decoratedRender) redraw(); });
		}
		const handleInput = (data: string) => {
			// Raw input includes key releases, mouse/focus reports and terminal replies.
			// Only an actual key or paste may return to editing.
			if (isKeyRelease(data)) return { consume: true };
			if (detailOpen || finding || ui.hasOverlay()) return;
			// Native selectors replace the editor without opening an overlay. Their
			// focused component owns navigation and cancellation, just like overlays.
			const focused = ui.getFocusedComponent();
			if (focused && !("getText" in focused)) return;
			// ponytail: pi 1.0.3 layout adapter for SGR pointer events; extend decoding only for legacy terminals.
			const mouse = /^\x1b\[<(\d+);(\d+);(\d+)([Mm])$/.exec(data);
			if (mouse) {
				const button = Number(mouse[1]);
				if (button & 64) { click = undefined; setHover(-1); return; } // Keep native wheel scrolling.
				const x = Number(mouse[2]) - 1, y = Number(mouse[3]) - 1;
				const indicator = (ui as unknown as {
					scrollToEndIndicatorRect?: { row: number; column: number; width: number };
				}).scrollToEndIndicatorRect;
				if (indicator && mouse[4] === "M" && !(button & 32) && (button & 3) === 0
					&& y === indicator.row && x >= indicator.column && x < indicator.column + indicator.width) {
					click = undefined;
					setHover(-1);
					return;
				}
				const motion = !!(button & 32) && (button & 3) === 3;
				if (mouse[4] === "M" && (button === 0 || motion)) {
					const row = pointerRow(ui, scroll, x, y);
					const index = blocks.findIndex(block => row >= block.row && row < block.row + block.height);
					if (motion) { click = undefined; setHover(index); }
					else {
						setHover(-1);
						const block = blocks[index];
						if (block && doubleClick(block, scroll, ui, x, y)) openBlock(ctx, block, `Full output · ${index + 1}/${blocks.length} · ${block.label}`);
						else if (index >= 0) { select(index); ui.requestRender(); }
					}
				} else if (button !== 0 || mouse[4] !== "m") click = undefined;
				return { consume: true };
			}
			click = undefined;
			setHover(-1);
			notice = "";
			if (data.startsWith("\x1b") && !parseKey(data) && !decodeKittyPrintable(data)
				&& !data.startsWith("\x1b[200~")
				&& !(["home", "end", "pageUp", "pageDown"] as const).some(key => matchesKey(data, key))) return;
			if (matchesKey(data, "escape") || matchesKey(data, "ctrl+c") || matchesKey(data, keys.selectOutput)) { stop(); return { consume: true }; }
			if (matchesKey(data, keys.quickActions)) {
				stop();
				void onActions(ctx, "output").catch(error => ctx.ui.notify(String(error), "error"));
				return { consume: true };
			}
			if (matchesKey(data, "up") || matchesKey(data, "down")) {
				select(selected + (matchesKey(data, "up") ? -1 : 1));
				redraw();
				return { consume: true };
			}
			if (matchesKey(data, "home") || matchesKey(data, "end") || matchesKey(data, "pageUp") || matchesKey(data, "pageDown")) {
				const page = Math.max(1, scroll.viewportHeight || ui.terminal.rows - 4);
				select(matchesKey(data, "home") ? 0 : matchesKey(data, "end") ? blocks.length - 1
					: selected + (matchesKey(data, "pageUp") ? -page : page));
				redraw();
				return { consume: true };
			}
			if (matchesKey(data, "y") || matchesKey(data, "p")) {
				const text = blocks[selected]?.text;
				if (!text?.trim()) notice = "Block has no text";
				else if (matchesKey(data, "p")) { quote(text); notice = "Quoted block"; }
				else void copyToClipboard(text)
					.then(() => { notice = "Copied block"; })
					.catch(error => { notice = `Copy failed: ${String(error)}`; })
					.finally(() => { if (document.render === decoratedRender) redraw(); });
				redraw();
				return { consume: true };
			}
			if (matchesKey(data, "shift+left") || matchesKey(data, "shift+right")) {
				jumpTurn(matchesKey(data, "shift+left") ? -1 : 1);
				return { consume: true };
			}
			if (matchesKey(data, "left") || matchesKey(data, "right")) {
				foldSelected(matchesKey(data, "left"));
				return { consume: true };
			}
			if (matchesKey(data, ":") || matchesKey(data, "shift+;")) {
				openFind();
				return { consume: true };
			}
			if (matchesKey(data, "[") || matchesKey(data, "]")) {
				const collapse = matchesKey(data, "[");
				for (const block of blocks) block.fold?.set(collapse);
				stick = 3;
				redraw();
				revealRow = blocks[selected]?.row;
				revealTries = 3;
				return { consume: true };
			}
			if ((matchesKey(data, "n") || matchesKey(data, "shift+n")) && find.getValue()) {
				jumpFind(matchesKey(data, "n") ? 1 : -1);
				redraw();
				return { consume: true };
			}
			if (matchesKey(data, "enter")) {
				const block = blocks[selected];
				if (block) openBlock(ctx, block, `Full output · ${selected + 1}/${blocks.length} · ${block.label}`);
				return { consume: true };
			}
			// Leave mode before editing/commands, without swallowing the first key.
			stop();
			return undefined;
		};
		const unsubscribe = ctx.ui.onTerminalInput(handleInput);
		// ponytail: pi 1.0.3 listener-set priority adapter; replace with a public priority API when available.
		const listeners = (ui as unknown as { inputListeners: Set<typeof handleInput> }).inputListeners;
		const previousListeners = [...listeners];
		listeners.clear();
		listeners.add(handleInput);
		for (const listener of previousListeners) listeners.add(listener);
		// Native pi enables only button-motion tracking under multiplexers; own all-motion only while browsing.
		const term = process.env.TERM?.toLowerCase() ?? "";
		const enableHoverTracking = (ui as unknown as { mouseEnabled: boolean }).mouseEnabled
			&& (!!process.env.TMUX || !!process.env.ZELLIJ || !!process.env.STY || term.startsWith("tmux") || term.startsWith("screen"));
		if (enableHoverTracking) ui.terminal.write("\x1b[?1003h");
		cleanup = () => {
			if (enableHoverTracking) ui.terminal.write("\x1b[?1003l");
			finishSearch?.();
			unsubscribe();
			if (document.render === decoratedRender) document.render = originalRender;
			if (document.handleMouse === decoratedMouse) document.handleMouse = originalMouse;
			ctx.ui.setStatus("build-ui-nav", undefined);
			// A fold's pending reveal belongs to this mode; left alone, it would undo the restore below.
			revealRow = undefined;
			// Restoring a position that was already the end must re-enter follow mode; otherwise
			// pi keeps painting the "jump to latest" badge over the last transcript row.
			if (followed || previousTop >= Math.max(0, scroll.contentHeight - scroll.viewportHeight)) scroll.scrollToEnd();
			else scroll.scrollTo(previousTop, { disableFollow: true });
			ui.requestRender();
		};
		redraw();
		if (!blocks.length) { stop(); if (!quiet) ctx.ui.notify("No completed text output on this branch yet.", "info"); }
	}
	return { attach, isActive: () => !!cleanup, isSearching: () => finding, settle, schedule, toggle, stop, dispose };
}
