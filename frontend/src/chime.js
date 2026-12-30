/** A short, soft sound for something that finished or waits for the person. Off until asked for. */

export const SOUND_STORAGE_KEY = "neo-notify-sound";

export function soundWanted(storage = globalThis.localStorage) {
  try {
    return storage?.getItem(SOUND_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

let context = null;

/**
 * Two notes made here, so there is no file to load. `asks` is the pair that goes up, like a
 * question; the other one comes down. Resolves to whether it could be played: a browser keeps
 * a page quiet until somebody has clicked in it.
 */
export async function playChime(asks = false, env = globalThis) {
  const Context = env.AudioContext || env.webkitAudioContext;
  if (!Context) return false;
  try {
    context = context || new Context();
    if (context.state === "suspended") await context.resume();
    if (context.state !== "running") return false;
    const start = context.currentTime + 0.02;
    (asks ? [523.25, 783.99] : [783.99, 523.25]).forEach((pitch, index) => {
      const note = context.createOscillator();
      const volume = context.createGain();
      const at = start + index * 0.16;
      note.type = "sine";
      note.frequency.value = pitch;
      volume.gain.setValueAtTime(0, at);
      volume.gain.linearRampToValueAtTime(0.12, at + 0.02);
      volume.gain.exponentialRampToValueAtTime(0.0001, at + 0.5);
      note.connect(volume).connect(context.destination);
      note.start(at);
      note.stop(at + 0.55);
    });
    return true;
  } catch {
    return false;
  }
}
