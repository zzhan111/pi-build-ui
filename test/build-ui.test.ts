import assert from "node:assert/strict";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { after, test } from "node:test";
import { loadShortcuts } from "../extensions/build-ui.ts";

const root = mkdtempSync(join(tmpdir(), "build-ui-"));
after(() => rmSync(root, { recursive: true, force: true }));
let count = 0;
const file = (content?: string) => {
	const path = join(root, `${count++}.json`);
	if (content !== undefined) writeFileSync(path, content);
	return path;
};

test("a missing config is created from the template and defaults apply", () => {
	const path = file();
	assert.deepEqual(loadShortcuts(path), { keys: { quickActions: "alt+k", selectOutput: "alt+o" } });
	assert.match(readFileSync(path, "utf8"), /"quickActions": "alt\+k"/);
	assert.deepEqual(loadShortcuts(path).keys, { quickActions: "alt+k", selectOutput: "alt+o" }, "the commented template parses");
});

test("valid rebinds are used", () => {
	assert.deepEqual(loadShortcuts(file('{ "quickActions": "ctrl+shift+k", "selectOutput": "f2" }')).keys,
		{ quickActions: "ctrl+shift+k", selectOutput: "f2" });
});

test("an unknown key name falls back to defaults with a warning instead of a dead shortcut", () => {
	for (const bad of ["hyper+k", "alt+kk", "Alt+K", "alt+alt+k"]) {
		const result = loadShortcuts(file(JSON.stringify({ quickActions: bad })));
		assert.deepEqual(result.keys, { quickActions: "alt+k", selectOutput: "alt+o" }, bad);
		assert.match(result.problem ?? "", /not a key name/, bad);
	}
});
