/** A short, soft sound for something that finished or waits for the person. Off until asked for. */

export const SOUND_STORAGE_KEY = "neo-notify-sound";

export function soundWanted(storage = globalThis.localStorage) {
  try {
    return storage?.getItem(SOUND_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

/** Reminders and timers are asked for one by one, so they ring unless that is switched off. */
export const RING_STORAGE_KEY = "neo-reminders-ring";

export function ringWanted(storage = globalThis.localStorage) {
  try {
    return storage?.getItem(RING_STORAGE_KEY) !== "0";
  } catch {
    return true;
  }
}

let context = null;

/** The sound of this page, or null while the browser keeps it quiet. */
async function sound(env) {
  const Context = env.AudioContext || env.webkitAudioContext;
  if (!Context) return null;
  context = context || new Context();
  if (context.state === "suspended") await context.resume();
  return context.state === "running" ? context : null;
}

/** Two notes one after the other, from `start` on. Returns what stops them. */
function twoNotes(made, pitches, start, loud) {
  return pitches.map((pitch, index) => {
    const note = made.createOscillator();
    const volume = made.createGain();
    const at = start + index * 0.16;
    note.type = "sine";
    note.frequency.value = pitch;
    volume.gain.setValueAtTime(0, at);
    volume.gain.linearRampToValueAtTime(loud, at + 0.02);
    volume.gain.exponentialRampToValueAtTime(0.0001, at + 0.5);
    note.connect(volume).connect(made.destination);
    note.start(at);
    note.stop(at + 0.55);
    return note;
  });
}

/**
 * Two notes made here, so there is no file to load. `asks` is the pair that goes up, like a
 * question; the other one comes down. Resolves to whether it could be played: a browser keeps
 * a page quiet until somebody has clicked in it.
 */
export async function playChime(asks = false, env = globalThis) {
  try {
    const made = await sound(env);
    if (!made) return false;
    twoNotes(made, asks ? [523.25, 783.99] : [783.99, 523.25], made.currentTime + 0.02, 0.12);
    return true;
  } catch {
    return false;
  }
}

const RING_EVERY = 1.6;
export const RING_SECONDS = 120;

/**
 * A reminder rings twice, a timer or an alarm for two minutes. All of it is handed to the
 * browser at once: a page in the background is woken far too seldom to ring by the clock.
 * Resolves to what stops it, or to null when nothing could be played.
 */
export async function ring(insists = false, env = globalThis) {
  try {
    const made = await sound(env);
    if (!made) return null;
    const times = insists ? Math.floor(RING_SECONDS / RING_EVERY) : 2;
    const notes = Array.from({ length: times }, (_, index) =>
      twoNotes(made, [783.99, 1046.5], made.currentTime + 0.05 + index * RING_EVERY, 0.3)).flat();
    return () => notes.forEach((note) => note.disconnect());
  } catch {
    return null;
  }
}
