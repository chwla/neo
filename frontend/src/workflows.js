/** What the workflow screen says about steps, schedules and runs. No React in here. */

import { formatClock } from "./chatPresentation.js";

export const KINDS = [
  { id: "ask", label: "Ask Neo", hint: "What should Neo do? For example: Summarise it in five short points." },
  { id: "web", label: "Search the web", hint: "What should Neo look up?" },
  { id: "app", label: "Use my apps", hint: "What should Neo do, and in which app? For example: Read today's new messages in Mail." },
  { id: "note", label: "Save as a note", hint: "A title for the note, if you like" },
  { id: "pause", label: "Wait for my OK", hint: "What do you want to check first?" },
  { id: "project", label: "Work in a folder", hint: "What should be done in the folder?" },
];

export const KIND = Object.fromEntries(KINDS.map((kind) => [kind.id, kind]));

/** Steps that cannot be saved without words. The others have a sensible default. */
export const NEEDS_TEXT = new Set(["ask", "web", "app", "project"]);

export const EXAMPLES = [
  "Every weekday at 8, look up the top technology news and give me five short points",
  "Plan vegetarian dinners for the week, then make one shopping list",
  "Look up how to start a small herb garden, explain it simply and save it as a note",
];

export const DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

export function timezone() {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
  } catch {
    return "UTC";
  }
}

export function describeSchedule(schedule) {
  if (!schedule) return "Runs when you start it";
  const days = [...schedule.days].sort((a, b) => a - b);
  const key = days.join("");
  const when = key === "0123456" ? "Every day"
    : key === "01234" ? "Weekdays"
      : key === "56" ? "Weekends"
        : days.length === 1 ? `Every ${DAYS[days[0]]}`
          : `Every ${days.slice(0, -1).map((day) => DAYS[day]).join(", ")} and ${DAYS[days.at(-1)]}`;
  // Stored as "07:30". Any date will do to have it written like the times in a chat.
  return `${when} at ${formatClock(new Date(2000, 0, 1, ...schedule.time.split(":")))}`;
}

export function isLive(run) {
  return run?.status === "running" || run?.status === "waiting";
}

/** Where one step of a run stands: done, now, waiting, failed, stopped or later. */
export function stepState(run, index) {
  if (index < run.step) return "done";
  if (index > run.step) return "later";
  return { running: "now", waiting: "waiting", failed: "failed", stopped: "stopped" }[run.status] || "done";
}

/** What the steps before found was in a conversation that is deleted: only a new run helps. */
export const conversationGone = (run) => (run.status === "stopped" || run.status === "failed") && !run.chat_id && run.step > 0;

export function describeRun(run) {
  if (!run) return "Not run yet";
  const count = `${Math.min(run.step + 1, run.steps.length)} of ${run.steps.length}`;
  if (run.status === "running") return run.message || `Step ${count}: ${KIND[run.steps[run.step]?.kind]?.label || "Working"}`;
  if (run.status === "waiting") return run.message || "Waiting for your OK";
  if (run.status === "failed") return `Stopped at step ${count}. ${run.message || ""}${conversationGone(run) ? " The conversation was deleted since." : ""}`.trim();
  if (run.status === "stopped") return run.message ? `Stopped at step ${count}. ${run.message}` : `Stopped at step ${count}`;
  return "Finished";
}

/** What still has to be filled in before this can be saved, or null. */
export function missing(draft) {
  if (!draft.name.trim()) return "Give the workflow a name.";
  if (!draft.steps.length) return "Add at least one step.";
  for (const [index, step] of draft.steps.entries()) {
    if (NEEDS_TEXT.has(step.kind) && !step.text.trim()) return `Say what step ${index + 1} should do.`;
    if (step.kind === "project" && !step.repo_id) return `Choose a folder for step ${index + 1}.`;
  }
  if (draft.schedule && !draft.schedule.days.length) return "Choose at least one day.";
  if (draft.schedule && !draft.schedule.time) return "Choose a time.";
  return null;
}
