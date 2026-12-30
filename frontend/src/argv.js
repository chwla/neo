// A command as people type it, and as the server wants it: one text per part, never through a shell.

/** The parts of a typed command. Quotes keep what is between them together, as in a terminal. */
export function toArgv(typed) {
  const parts = [];
  let part = null;
  let quote = "";
  for (const sign of String(typed ?? "")) {
    if (quote) {
      if (sign === quote) quote = "";
      else part += sign;
    } else if (sign === '"' || sign === "'") {
      quote = sign;
      part ??= "";
    } else if (/\s/.test(sign)) {
      if (part !== null) parts.push(part);
      part = null;
    } else part = (part ?? "") + sign;
  }
  if (quote) throw new Error("A quotation mark in the command has no second one.");
  if (part !== null) parts.push(part);
  return parts;
}

/** The other way round, to show it. */
export const asTyped = (argv) => (argv || [])
  .map((part) => (part && !/[\s"']/.test(part) ? part : `"${part.replaceAll('"', `"'"'"`)}"`))
  .join(" ");
