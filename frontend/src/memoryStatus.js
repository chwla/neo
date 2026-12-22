const NOTES = {
  saved: "Saved to memory",
  updated: "Memory updated",
  removed: "Removed from memory",
  not_saved: "Not saved to memory",
  not_saved_secret: "Not saved: Neo never keeps passwords, codes or standing permissions in memory",
  saved_withheld: "Saved to memory, without the password, code or permission",
};

/** The note for a reply. Older replies only say what did not work: the rest is in Memory. */
export function memoryNote(state, fresh) {
  const notice = state?.notice;
  return fresh || notice === "not_saved" || notice === "not_saved_secret"
    ? NOTES[notice] ?? ""
    : "";
}

export function waitsForMemory(state) {
  return state?.status === "scheduled" || state?.status === "recovering";
}

// Usually there after the second look. A slow computer may take minutes; then the note is
// left out rather than asked for forever.
const DELAYS = [2, 4, 8, 15, 30, 60, 120].map((seconds) => seconds * 1000);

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
