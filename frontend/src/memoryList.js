// What the Memory window shows, without the window: which memories belong where, and in what
// order; what the person's choices mean in one sentence; how a file is read in.

/** Rows drawn at first; the rest on request, so thousands of memories open as fast as ten. */
export const ROWS = 120;
/** How many memories one request takes in (keeping.MOST_AT_ONCE). */
const AT_ONCE = 200;

const plain = (text) => String(text || "").normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

/** Whether every word looked for is in the memory. */
export function matches(record, looked) {
  const text = plain(worded(record));
  return plain(looked).split(/\s+/).every((word) => text.includes(word));
}

/** A memory as it reads on screen: "Name: Kit", not only "Kit". */
export function worded(record) {
  const text = String(record.display_text || "");
  if (text === "[sensitive memory]") return "Something private you asked Neo to remember";
  return record.called ? `${record.called}: ${text}` : text;
}

// Scope decides who can read a memory; `learned_in` only says where it was said. Both put it
// under a project here: a personal fact told inside a project still came from there.
export function belongsToProject(record, projectId) {
  return record.scope?.project_id === projectId
    || (record.learned_in || []).some((entry) => entry.project_id === projectId);
}

/** A view is "all", "answer" (the memories of one answer), "pinned", "here", "category:KEY" or "project:ID". */
export function inView(record, view, ofAnswer = []) {
  if (view === "all") return true;
  if (view === "answer") return ofAnswer.includes(record.id);
  if (view === "pinned") return Boolean(record.pinned);
  if (view === "here") return Boolean(record.here_only);
  const cut = view.indexOf(":");
  const id = view.slice(cut + 1);
  return view.slice(0, cut) === "project" ? belongsToProject(record, id) : record.category === id;
}

/** Pinned ones first, then the order that was asked for. */
export function sorted(records, order) {
  const time = (record) => Date.parse(String(record.created_at || "")) || 0;
  const by = {
    oldest: (a, b) => time(a) - time(b),
    az: (a, b) => String(a.display_text || "").localeCompare(
      String(b.display_text || ""), undefined, { sensitivity: "base" },
    ),
    newest: (a, b) => time(b) - time(a),
  }[order];
  return [...records].sort((a, b) => Number(Boolean(b.pinned)) - Number(Boolean(a.pinned)) || by(a, b));
}

const SAVES = {
  by_itself: "Neo saves by itself",
  after_yes: "Neo asks you before it saves",
  when_asked: "Neo saves only what you tell it to",
};

/** The person's choices, as one line at the top of the window. */
export function howItIs(choices) {
  if (!choices) return "";
  if (!choices.on) return "Memory is off. Neo saves nothing and uses nothing of this.";
  const others = [
    choices.share_online && "online AIs",
    choices.share_coding_apps && "coding apps",
  ].filter(Boolean);
  const readers = others.length
    ? `AIs on this computer${others.length > 1 ? "," : " and"} ${others.join(" and ")} may read it.`
    : "Only AIs on this computer may read it.";
  return `${SAVES[choices.saving] || SAVES.by_itself}. ${readers}`;
}

function parts(list) {
  const cut = [];
  for (let at = 0; at < list.length; at += AT_ONCE) cut.push(list.slice(at, at + AT_ONCE));
  return cut;
}

/** What to send for a file or a pasted list: Neo's own file, or one memory a line. */
export function toTakeIn(text) {
  let file = null;
  try {
    file = JSON.parse(text);
  } catch {
    // Not Neo's own file, so a list.
  }
  if (Array.isArray(file?.memories)) return parts(file.memories).map((memories) => ({ memories }));
  if (file && typeof file === "object") return [];
  return parts(text.split(/\r?\n/).filter((line) => line.trim())).map((lines) => ({ text: lines.join("\n") }));
}

/** The result of taking a file in, said as people say it. */
export function takenIn({ added, known, refused, not_pinned: notPinned }) {
  const said = [added === 1 ? "1 memory added" : `${added} memories added`];
  if (known) said.push(`${known} ${known === 1 ? "was" : "were"} there already`);
  if (refused) said.push(`${refused} not taken`);
  if (notPinned) said.push(`${notPinned} not always in mind, because only a few short ones can be`);
  return `${said.join(", ")}.`;
}

/** The last moment of a day as the person's calendar has it, and back to that day. */
export const endOfDay = (day) => (day ? new Date(`${day}T23:59:59`).toISOString() : null);
/** The server's times are UTC, with or without saying so. */
export const momentOf = (moment) => new Date(/[zZ]|[+-]\d\d:\d\d$/.test(moment) ? moment : `${moment}Z`);
export function dayInWords(moment, language) {
  return momentOf(moment).toLocaleDateString(language, { day: "numeric", month: "long", year: "numeric" });
}
export function dayOf(moment) {
  if (!moment) return "";
  const at = momentOf(moment);
  const two = (number) => String(number).padStart(2, "0");
  return `${at.getFullYear()}-${two(at.getMonth() + 1)}-${two(at.getDate())}`;
}
