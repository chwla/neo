// Words and values of the page about Neo using the computer.

export const ruleWords = (rule) => (rule === "always" ? "Always allowed" : "Never");

export const keepValue = (days) => (days === null || days === undefined ? "chat" : String(days));

export function clock(iso) {
  return new Date(iso).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
}

export function when(iso) {
  return new Date(iso).toLocaleString(undefined, { day: "numeric", month: "short", hour: "numeric", minute: "2-digit" });
}

/** What the person had asked for, in one line. */
export function askedFor(task) {
  const line = (task.asked ?? "").split("\n")[0].trim();
  return line || "A task";
}
