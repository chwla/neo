/**
 * Neo's small window, which opens over other apps (`app/desk` starts it at `/?bar=1`).
 *
 * It is the ordinary page with little around it, so everything a chat can do works there. On a
 * Mac the program with the icon holds the page and does what is told through `toDesk`;
 * elsewhere it is a window of the browser, which can do these things itself.
 */

const KEPT = "neo-small-window";

/** Whether this page is the small window. Remembered, because the page changes its own address. */
export function isSmall(env = globalThis) {
  try {
    if (new URLSearchParams(env.location?.search ?? "").has("bar")) {
      env.sessionStorage?.setItem(KEPT, "1");
      return true;
    }
    return env.sessionStorage?.getItem(KEPT) === "1";
  } catch {
    return false;
  }
}

export const SMALL = typeof window !== "undefined" && isSmall(window);

//: With nothing said yet there is room for the scene, the message box and an open menu.
export const HOME_HEIGHT = 360;
//: The same with something that was selected above the message box.
export const BRING_HEIGHT = 450;
export const TALL_HEIGHT = 640;
//: After this long without a word the small window begins a new chat.
export const FRESH_AFTER_MS = 10 * 60 * 1000;

/** The program with the icon, if it holds this page. Whether it was told. */
export function toDesk(message, env = globalThis) {
  const line = env.webkit?.messageHandlers?.desk;
  if (!line) return false;
  line.postMessage(JSON.stringify(message));
  return true;
}

export function heldByDesk(env = globalThis) {
  return Boolean(env.webkit?.messageHandlers?.desk);
}

/** The strip was taken hold of. A browser's window has a frame of its own for that. */
export function drag(event, env = globalThis) {
  if (event.button === 0 && !event.target.closest("button")) toDesk({ drag: true }, env);
}

export function putAway(env = globalThis) {
  if (!toDesk({ hide: true }, env)) env.close?.();
}

export function setHeight(height, env = globalThis) {
  if (!toDesk({ height }, env) && Math.abs(env.innerHeight - height) > 24) {
    env.resizeBy?.(0, height - env.innerHeight);
  }
}

/** Open a page of Neo, or of the web, in the person's browser. */
export function openOutside(address, env = globalThis) {
  if (!toDesk({ open: address }, env)) env.open?.(address, "_blank", "noopener");
}

/** Where a click on a link should lead, if that is out of the small window. */
export function leadsOutside(event, here) {
  if (event.defaultPrevented || event.button !== 0) return "";
  const link = event.target?.closest?.("a[href]");
  if (!link || link.hasAttribute("download")) return "";
  const address = new URL(link.href, here);
  if (!/^(https?|mailto):$/.test(address.protocol)) return "";
  return address.origin !== new URL(here).origin || link.target === "_blank" ? address.href : "";
}

/** What was selected in another app, as a file that goes along with the message. */
export function selectionFile({ text, app }) {
  const from = (app || "").replace(/[\\/:*?"<>|\p{Cc}]/gu, " ").trim();
  return new File([text], from ? `Selected in ${from}.txt` : "Selected text.txt", { type: "text/plain" });
}

let numbered = 0;

/** That, before it is sent: only this page has it, and it is stored nowhere. */
export function selectionChip(found) {
  numbered += 1;
  const name = selectionFile(found).name.replace(/\.txt$/, "");
  return { id: `selected-${numbered}`, display_name: name, metadata: {}, selected: { text: found.text, app: found.app } };
}

/** The first words of it, for its chip. */
export function firstWords(text, most = 60) {
  const line = text.replace(/\s+/g, " ").trim();
  return line.length > most ? `${line.slice(0, most).trimEnd()}\u2026` : line;
}

/** What people mostly want of a text: the button, the words, and whether they are the whole message. */
export const FOR_A_TEXT = [
  ["Explain it", "Explain the selected text in simple words.", true],
  ["Make it shorter", "Make the selected text shorter. Keep its meaning and its language.", true],
  ["Fix the writing", "Correct the spelling and grammar of the selected text and give me the corrected text.", true],
  ["Write a reply", "Write a reply to the selected text.", true],
  ["Translate it", "Translate the selected text into ", false],
];

const KEYS = {
  darwin: { alt: "\u2325", ctrl: "\u2303", shift: "\u21e7", cmd: "\u2318", plus: "" },
  win32: { alt: "Alt", ctrl: "Ctrl", shift: "Shift", cmd: "Win", plus: "+" },
};

/** "alt+space" as it stands on the keyboard: \u2325 Space, or Alt+Space. */
export function keysShown(keys, mac) {
  const names = mac ? KEYS.darwin : KEYS.win32;
  const parts = keys.split("+").slice(0, -1).map((key) => names[key] ?? key);
  return mac ? `${parts.join("")} Space` : [...parts, "Space"].join("+");
}

/**
 * What stands above the box after the person called for the small window. Selected text that was
 * never sent goes when other text comes, and when they call again without having written
 * anything to it: it would go out with a question it has nothing to do with.
 */
export function chipsAfterCall(files, { anew = false, words = "", text = "", app = "" }) {
  const gone = text || (anew && !words.trim());
  const left = gone ? files.filter((file) => !file.selected) : files;
  return text ? [...left, selectionChip({ text, app })] : left;
}
