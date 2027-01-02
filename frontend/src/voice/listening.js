/**
 * Hearing when somebody speaks and when they have finished, from the loudness of the microphone
 * alone.
 *
 * Rooms differ and so do microphones, so nothing here is compared with a fixed loudness. The
 * quietest the room has been lately is its floor, and a voice is what stands well above it.
 * Speech is full of short gaps, so only a pause that lasts ends a sentence, and a click or a
 * cough that is over at once never begins one.
 */

const LOUDER = 3; // times the floor
const FAINT = 0.006; // below this no microphone hears words
const BEGINS_MS = 180;
const FLOOR_MS = 4000;

/** Quiet for so long may be the end, so what was said can be looked at already. */
export const PAUSES_MS = 450;
/** Quiet for so long is the end, whatever was said. */
export const ENDS_MS = 2000;

export function createListener({ pauses = PAUSES_MS, ends = ENDS_MS } = {}) {
  let quiet = []; // [time, level], for the floor
  let loudSince = null;
  let heardAt = null;
  let speaking = false;
  let paused = false;
  let known = null; // the floor as it was when last looked back
  let dealt = -Infinity; // up to when everything has been dealt with

  /**
   * Somebody who already speaks when this begins is all the room there is. Only the first quiet
   * shows that it was a voice, so what came before is measured again by it.
   */
  function wasSpeaking(bar) {
    let since = null;
    let last = null;
    for (const [at, level] of quiet) {
      if (at <= dealt || level <= bar) continue;
      if (last === null || at - last > BEGINS_MS) since = at;
      last = at;
    }
    if (last === null || last - since < BEGINS_MS) return false;
    loudSince = since;
    heardAt = last;
    speaking = true;
    paused = false;
    return true;
  }

  return {
    /** What a voice has to be louder than besides the room: Neo's own, while it reads aloud. */
    over: 0,
    pauses,

    /** Takes one loudness. Says "begins", "pauses", "resumes" and "ends" as they happen, else "". */
    hear(level, now) {
      quiet = quiet.filter(([at]) => now - at < FLOOR_MS);
      quiet.push([now, level]);
      const floor = Math.min(...quiet.map(([, one]) => one));
      const bar = Math.max(FAINT, floor * LOUDER, this.over);
      if (known === null || floor > known) known = floor;
      if (floor < known / 2) {
        known = floor;
        if (!speaking && wasSpeaking(bar)) return "begins";
      }
      if (level > bar) {
        loudSince ??= now;
        heardAt = now;
        if (!speaking && now - loudSince >= BEGINS_MS) {
          speaking = true;
          paused = false;
          return "begins";
        }
        if (paused && now - loudSince >= BEGINS_MS / 2) {
          paused = false;
          return "resumes";
        }
        return "";
      }
      if (heardAt === null || now - heardAt > BEGINS_MS) loudSince = null;
      if (speaking && now - heardAt >= ends) {
        this.finish();
        return "ends";
      }
      if (speaking && !paused && now - heardAt >= this.pauses) {
        paused = true;
        return "pauses";
      }
      return "";
    },

    /** How long it has been quiet since the last word. */
    quietFor: (now) => (heardAt === null ? Infinity : now - heardAt),

    /** What was said is dealt with: the next word begins a new sentence. */
    finish() {
      dealt = quiet.at(-1)?.[0] ?? dealt;
      speaking = false;
      paused = false;
      loudSince = null;
      heardAt = null;
    },

    /** How much of the past may still turn out to be speech, in milliseconds. */
    get doubt() {
      return known !== null && known <= FAINT ? 0 : FLOOR_MS;
    },

    get speaking() {
      return speaking;
    },
  };
}

/** What people say to stop somebody, on its own. Within a sentence it is part of the sentence. */
const STOP = new Set([
  "stop", "stop it", "stop that", "stop now", "stop please", "please stop", "neo stop", "stop neo",
  "cancel", "cancel that", "cancel it", "halt", "enough",
  "stopp", "halt an", "hör auf", "abbrechen", "arrête", "arrêtez", "annule", "annuler",
  "para", "detente", "cancela", "basta", "fermati", "annulla", "pare", "रुको", "रुक जाओ", "बस",
]);

/** What people say to agree. It is never taken as a yes: a room has more than one person in it. */
const YES = new Set([
  "yes", "yes please", "yeah", "yep", "ok", "okay", "sure", "go ahead", "do it", "yes do it",
  "allow", "allow it", "allow once", "confirm", "ja", "ja bitte", "mach das", "oui", "vas y", "sí",
  "si", "hazlo", "claro", "sim", "va bene", "हाँ", "हां", "जी हाँ", "ठीक है",
]);

const plain = (text) => String(text ?? "").toLocaleLowerCase().normalize("NFC")
  .replace(/[^\p{L}\p{M}\p{N}\s]/gu, " ").replace(/\s+/g, " ").trim();

/** Words that change nothing about it. */
const BESIDES = new Set(["please", "now", "neo", "bitte", "jetzt", "no", "nein", "non"]);

/** Whether that is all that was said, also twice or in two ways: "Stop, stop!", "Yes, go ahead." */
function only(phrases, words, found = false) {
  if (!words.length || words.length > 8) return found && !words.length;
  const one = (n) => words.length >= n && phrases.has(words.slice(0, n).join(" "));
  return [3, 2, 1].some((n) => one(n) && only(phrases, words.slice(n), true))
    || (BESIDES.has(words[0]) && only(phrases, words.slice(1), found));
}

export const asksToStop = (text) => only(STOP, plain(text).split(" "));
export const agrees = (text) => only(YES, plain(text).split(" "));

/** A last word after which more is to come, so somebody who is thinking is given the time. */
const MORE = new Set([
  "and", "or", "but", "because", "if", "when", "the", "a", "an", "to", "of", "my", "your", "um", "uh",
  "und", "oder", "aber", "weil", "wenn", "der", "die", "das", "ein", "eine", "zu", "äh",
  "et", "ou", "mais", "parce", "le", "la", "les", "un", "une", "de", "euh",
  "y", "o", "pero", "porque", "el", "los", "las", "e", "ma", "perché", "il", "और", "या", "लेकिन", "कि",
]);

export function soundsUnfinished(text) {
  const said = String(text ?? "").trim();
  return /(?:[,;:\p{Pd}]|\.{2,}|\u2026)$/u.test(said) || MORE.has(plain(said).split(" ").at(-1));
}

/** Whether what was heard is only Neo's own voice, from the words it was just reading. */
export function isItself(heard, reading) {
  const words = plain(heard).split(" ").filter(Boolean);
  if (!words.length) return true;
  const own = new Set(plain(reading).split(" "));
  return words.filter((word) => own.has(word)).length >= words.length * 0.7;
}
