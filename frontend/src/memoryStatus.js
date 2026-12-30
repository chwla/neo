const NOTES = {
  saved: "Saved to memory",
  updated: "Memory updated",
  removed: "Removed from memory",
  not_saved: "Not saved to memory",
  not_saved_secret: "Not saved: Neo never keeps passwords, codes or standing permissions in memory",
  not_forgotten: "Nothing was forgotten: no memory clearly fits. Look at them",
  asks: "Neo asks whether to remember something",
  saved_withheld: "Saved to memory, without the password, code or permission",
};

/** Said on the window to open what Neo remembers. */
export const OPEN_MEMORY = "neo:open-memory";

/** The note for a reply. Older replies only say what did not work: the rest is in Memory. */
export function memoryNote(state, fresh) {
  const notice = state?.notice;
  return fresh || ["asks", "not_saved", "not_saved_secret", "not_forgotten"].includes(notice)
    ? NOTES[notice] ?? ""
    : "";
}

/** What memory was for one answer: which went along, how many did not, what is to be asked. */
export function memoryUse(message) {
  const use = message.metadata?.memory_use ?? message.metadata?.timings?.memory ?? {};
  const ask = use.ask ?? (message.metadata?.memory_plan === "ask" ? "read_with_plan" : undefined);
  return { used: Array.isArray(use.used) ? use.used : [], kept: Number(use.kept) || 0, ask };
}

/**
 * Which answer asks "may this AI read your memories?": the newest one, and none once the person
 * has decided. ``load`` gives the decisions, and is asked only when there is something to ask.
 */
export function memoryQuestions(load) {
  const waiting = new Map(); // message id -> what it asks
  const listeners = new Set();
  let decided = null;
  let loading = null;
  const tell = () => listeners.forEach((listener) => listener());
  return {
    add(id, ask) {
      waiting.set(id, ask);
      loading ??= load().then((choices) => { decided = choices; }, () => { loading = null; }).finally(tell);
      tell();
      return () => { waiting.delete(id); tell(); };
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    asks(id) {
      const ask = waiting.get(id);
      if (!ask || !decided || decided[ask] != null) return false;
      return [...waiting].every(([other, its]) => its !== ask || other <= id);
    },
    /** Something was decided, here or on the Memory page. */
    now(choices) {
      decided = { ...decided, ...choices };
      tell();
    },
  };
}

const NOTHING = [];

/**
 * What waits for the person's yes, by the answer that asks. Only the newest of the answers on
 * screen asks; ``load`` gives everything that waits, and is asked once for each new question.
 */
export function memoriesWaiting(load) {
  const asking = new Map(); // message id -> ids of what it asks about
  const looked = new Set();
  const settled = new Set();
  const listeners = new Set();
  let entries = new Map();
  let shown = new Map();
  let wanted = null;
  const tell = () => {
    shown = new Map();
    listeners.forEach((listener) => listener());
  };
  const take = (list, all) => {
    if (all) entries = new Map();
    for (const entry of list) if (!settled.has(entry.id)) entries.set(entry.id, entry);
  };
  const mine = (id) => (asking.get(id) ?? NOTHING).map((one) => entries.get(one)).filter(Boolean);
  const newest = (id) => [...asking.keys()].every((other) => other <= id || !mine(other).length);
  return {
    add(id, ids) {
      asking.set(id, ids);
      const unknown = ids.filter((one) => !looked.has(one));
      if (unknown.length) {
        unknown.forEach((one) => looked.add(one));
        // A long chat opens with many answers that ask: one request answers them all.
        if (!wanted) {
          wanted = [];
          queueMicrotask(() => {
            const all = wanted;
            wanted = null;
            load().then((list) => take(list), () => all.forEach((one) => looked.delete(one))).then(tell);
          });
        }
        wanted.push(...unknown);
      }
      tell();
      return () => { asking.delete(id); tell(); };
    },
    subscribe(listener) {
      listeners.add(listener);
      return () => listeners.delete(listener);
    },
    /** What this answer asks about, the same list until something changes. */
    of(id) {
      if (!asking.has(id) || !newest(id)) return NOTHING;
      if (!shown.has(id)) shown.set(id, mine(id));
      return shown.get(id);
    },
    /** Whether something of this answer waits that it does not ask about itself. */
    elsewhere(id) {
      return mine(id).length > 0 && !newest(id);
    },
    /** Decided, here or on the Memory page. */
    settled(one) {
      settled.add(one);
      entries.delete(one);
      tell();
    },
    /** All that waits, as the Memory page has just read it. */
    now(list) {
      take(list, true);
      tell();
    },
    again() {
      return load().then((list) => take(list, true), () => {}).then(tell);
    },
  };
}

export function waitsForMemory(state) {
  return state?.status === "scheduled" || state?.status === "recovering";
}

// What is said plainly is there at once, the rest once a model has looked. A slow computer may
// take minutes; then the note is left out rather than asked for forever.
const DELAYS = [0.5, 1.5, 2, 4, 8, 15, 30, 60, 120].map((seconds) => seconds * 1000);

/** Ask now and then until the result is there, only while the page is visible. */
export function watchMemory(load, done, page = document, delays = DELAYS) {
  let timer = null;
  let step = 0;
  let stopped = false;
  let looking = false;
  const stop = () => {
    stopped = true;
    clearTimeout(timer);
    page.removeEventListener("visibilitychange", next);
  };
  async function look() {
    timer = null;
    looking = true;
    const state = await load().catch(() => null);
    looking = false;
    if (stopped) return;
    if (state && !waitsForMemory(state)) {
      stop();
      done(state);
      return;
    }
    next();
  }
  function next() {
    if (stopped || looking || timer !== null || page.hidden) return;
    if (step >= delays.length) {
      stop();
      return;
    }
    timer = setTimeout(() => {
      if (page.hidden) {
        timer = null; // goes on when the page is looked at again
        return;
      }
      step += 1;
      look();
    }, delays[step]);
  }
  page.addEventListener("visibilitychange", next);
  next();
  return stop;
}
