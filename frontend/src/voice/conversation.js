/**
 * The course of a conversation without hands. No React and no browser in here: it is told how
 * loud the microphone is, about 23 times a second, and what was recorded is also its clock: where
 * the page is busy, seconds of sound arrive at once, and by any other clock they were no time.
 *
 * The microphone stays open from beginning to end. Opening it again for every sentence cost its
 * first word, and there was no speaking over Neo while it read.
 *
 * Somebody has finished when they are quiet and what they said sounds finished. So the words are
 * looked at in a short pause already; when they go on speaking, that look is thrown away. Where
 * writing down takes long, it waits for a real pause, or a slow computer would never be done.
 *
 * Neo hears itself where the browser cannot take its voice out. How loud that is gets learned
 * while it reads, and only what is clearly louder makes it fall silent. If it turns out to be
 * its own words after all, or a cough, it reads on from the same sentence.
 */

import {
  agrees, asksToStop, createListener, isItself, PAUSES_MS, soundsUnfinished,
} from "./listening.js";

const RATE = 16000;
const BEFORE = 0.6; // seconds kept from before a voice is noticed, for its first sound
const BEFORE_OVER = 0.4; // less while Neo reads, or its last word stands before theirs
const SETTLED_MS = 700;
const SLOW_MS = 1500;
const SLOW_PAUSES_MS = 1100;
const LONGEST = 120; // seconds
const LEARNS_MS = 900;
const CLEARLY = 1.8; // times Neo's own voice
const WORDLESS = 3; // sounds without words before they are taken for its own voice

/**
 * ``microphone`` has ``length`` (samples since it was opened), ``seconds`` (what it still holds),
 * ``levels()`` (how loud that was), ``recording()`` and ``keepFrom(position)``. ``reader`` has
 * ``reading()``, ``sounds()`` (it can be heard), ``words()``, ``hold()``, ``goOn()`` and
 * ``stop()``. ``transcribe(pcm)`` resolves to the words.
 *
 * ``engine.free`` resolves once the speech engine has nothing more to write down. It does one
 * thing at a time and finishes what it began, also when the talk it was for is over: asked for
 * more meanwhile, a slow computer would have to refuse in the end. So talks share it.
 */
export function createConversation({
  microphone, transcribe, reader, asking = () => false, engine = { free: Promise.resolve() },
  onSay, onStop, onYes, onError, onChange,
}) {
  const listener = createListener();
  let look = null; // what is being written down: { upTo, text, over }
  let due = false;
  let held = false; // the reading rests because somebody spoke
  let own = null; // Neo's voice in this reading, as the microphone hears it: { since, levels }
  let loudest = 0; // since the reading was held
  let usual = null; // how loud its own voice is, once known
  let learned = 0; // from a time it was taken for a person
  let wordless = 0;
  let shown = "";
  let ended = false;

  function show() {
    const now = look && !listener.speaking ? "understanding" : listener.speaking ? "hearing" : "listening";
    if (now !== shown) onChange?.(shown = now);
  }

  async function lookAt() {
    const mine = { upTo: microphone.length, text: null, over: false };
    look = mine;
    due = false;
    const sound = microphone.recording();
    const before = engine.free;
    let done;
    engine.free = new Promise((resolve) => { done = resolve; });
    try {
      await before;
      if (look !== mine) return;
      const began = performance.now();
      const text = await transcribe(sound);
      listener.pauses = performance.now() - began > SLOW_MS ? SLOW_PAUSES_MS : PAUSES_MS;
      if (look === mine) mine.text = String(text ?? "").trim();
    } catch (error) {
      if (look === mine && !ended) onError?.(error);
    } finally {
      done();
    }
  }

  function forgetLook() {
    look = null;
    due = false;
  }

  function settle(now) {
    const { text, upTo } = look;
    if (!look.over) listener.finish();
    look = null;
    microphone.keepFrom(upTo);
    const over = held;
    held = false;
    if (over && !asksToStop(text) && isItself(text, reader.words())) {
      // A cough is no measure: whoever coughs loudly speaks more quietly than that.
      if (text || (wordless += 1) >= WORDLESS) learned = Math.max(learned, loudest * CLEARLY);
      own = null;
      reader.goOn();
      return;
    }
    if (over) reader.stop();
    if (!text) return;
    if (asksToStop(text)) onStop();
    else if (asking() && agrees(text)) onYes();
    else onSay(text);
  }

  /** While Neo reads: whether its own voice is still being learned, so nothing counts yet. */
  function learns(level, now) {
    if (!reader.reading()) {
      if (own) {
        // The reading is over. Its last word is not the beginning of what comes next.
        own = null;
        wordless = 0;
        listener.over = 0;
        if (!listener.speaking && !look) microphone.keepFrom(microphone.length);
      }
      return false;
    }
    if (held) {
      loudest = Math.max(loudest, level);
      return false;
    }
    if (!own) {
      if (!reader.sounds()) return false;
      own = { since: now, levels: [] };
    }
    if (listener.speaking) return false;
    const learning = usual === null && now - own.since < LEARNS_MS;
    // What is louder than that may be a person: it must not raise what they have to be louder than.
    if (learning || level <= listener.over) own.levels.push(level);
    if (own.levels.length > 200) own.levels.shift();
    if (!learning && own.levels.length > 10) {
      const sorted = [...own.levels].sort((a, b) => a - b);
      usual = sorted[Math.floor(sorted.length * 0.9)];
    }
    if (usual !== null) listener.over = Math.max(learned, usual * CLEARLY);
    return learning;
  }

  function note(what) {
    if (what === "resumes") {
      if (look && !look.over) forgetLook();
      due = false;
    } else if (what === "pauses") {
      due = true;
    } else if (what === "ends") {
      if (look) look.over = true;
      else due = true;
    }
  }

  // What was said into a dictation before it became a conversation counts too.
  for (const [at, level] of microphone.levels()) note(listener.hear(level, at / RATE * 1000));

  return {
    hear(level) {
      if (ended) return;
      const now = microphone.length / RATE * 1000;
      const learning = learns(level, now);
      const what = learning ? "" : listener.hear(level, now);
      if (reader.reading() && !held && listener.speaking) {
        // Spoken over, or somebody was still speaking when it began to read.
        held = true;
        loudest = level;
        if (what === "begins") microphone.keepFrom(microphone.length - BEFORE_OVER * RATE);
        reader.hold();
      }
      note(what);
      if (!what && listener.speaking && !look && microphone.seconds > LONGEST) {
        listener.finish();
        due = true;
      }
      if (due && !look) {
        lookAt();
        if (!listener.speaking) look.over = true;
      }
      if (look?.text != null && (look.over || !look.text
        || (!soundsUnfinished(look.text) && listener.quietFor(now) >= SETTLED_MS))) settle(now);
      if (!listener.speaking && !look) {
        microphone.keepFrom(microphone.length - Math.max(BEFORE, listener.doubt / 1000) * RATE);
      }
      show();
    },
    end() {
      ended = true;
      forgetLook();
    },
  };
}
