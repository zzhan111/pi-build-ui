// Shared helpers for extensions. This directory has no index.ts, so pi does not load it as an extension.
import { Key, type KeyId } from "@earendil-works/pi-tui";

/** pi accepts any string as a shortcut and silently never fires an unknown one, so validate config input. */
export function isKeyId(value: unknown): value is KeyId {
	if (typeof value !== "string") return false;
	const modifiers = new Set<string>();
	let base = value;
	for (;;) {
		const match = /^(ctrl|shift|alt|super)\+/.exec(base);
		if (!match) break;
		if (modifiers.has(match[1])) return false;
		modifiers.add(match[1]);
		base = base.slice(match[0].length);
	}
	return /^[a-z0-9]$/.test(base) || Object.values(Key).some((key) => typeof key === "string" && key === base);
}
