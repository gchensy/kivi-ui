/** True on Apple platforms, where app shortcuts use ⌘ rather than Ctrl. */
export function isApplePlatform(): boolean {
  return typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);
}

/**
 * ⌘+key on Apple keyboards and Ctrl+key elsewhere, with no Shift or Alt, so
 * Ctrl+K stays the text fields' own on a Mac and ⌘⇧K stays the browser's.
 */
export function isModShortcut(event: KeyboardEvent, key: string): boolean {
  const mod = isApplePlatform() ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey;
  return mod && !event.altKey && !event.shiftKey && event.key.toLowerCase() === key;
}
