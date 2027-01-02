/** Saved prompts: finding one while typing, and the blanks in it. */

const MOST_SHOWN = 6;

/**
 * What a "/" at the start of an empty message brings up, best match first.
 *
 * Nothing once the words fit no name: a path or a command that starts with a slash is a message
 * like any other. `null` when nobody asked for the list.
 */
export function matching(prompts, value) {
  const asked = /^\/([^\n/]{0,40})$/.exec(value ?? "");
  if (!asked) return null;
  const words = asked[1].trim().toLowerCase();
  if (!words) return prompts.slice(0, MOST_SHOWN);
  const begins = [], has = [];
  for (const one of prompts) {
    const name = one.name.toLowerCase();
    if (name.startsWith(words) || name.includes(` ${words}`)) begins.push(one);
    else if (name.includes(words)) has.push(one);
  }
  return [...begins, ...has].slice(0, MOST_SHOWN);
}

/** Where the first [blank] of a prompt is, to be typed over. A Markdown link is none. */
export function firstBlank(text) {
  const found = /\[(?![ xX]\])[^\][\n]{1,60}\](?!\()/.exec(text);
  return found ? { start: found.index, end: found.index + found[0].length } : null;
}
