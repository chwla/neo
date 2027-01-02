/**
 * Reading an answer aloud, with the voices of this computer.
 *
 * Browsers also offer voices that send the text to a company to be spoken. Those are never
 * used: an answer that stayed on this computer does not leave it to be read out.
 */

import { useSyncExternalStore } from "react";

/** Where a language can be told by its letters alone. */
const SCRIPTS = [
  ["ja", /[\u3040-\u30ff]/], ["ko", /[\uac00-\ud7af]/], ["zh", /[\u4e00-\u9fff]/],
  ["hi", /[\u0900-\u097f]/], ["bn", /[\u0980-\u09ff]/], ["pa", /[\u0a00-\u0a7f]/], ["gu", /[\u0a80-\u0aff]/],
  ["ta", /[\u0b80-\u0bff]/], ["te", /[\u0c00-\u0c7f]/], ["kn", /[\u0c80-\u0cff]/], ["ml", /[\u0d00-\u0d7f]/],
  ["th", /[\u0e00-\u0e7f]/], ["ar", /[\u0600-\u06ff]/], ["he", /[\u0590-\u05ff]/], ["el", /[\u0370-\u03ff]/],
  ["uk", /[іїєґ]/i], ["ru", /[\u0400-\u04ff]/],
];

/** Small words that turn up in any few sentences of a language, and hardly in the others. */
const WORDS = {
  en: "the and is of to that it for with you this are be have your",
  de: "der die das und ist nicht ein eine mit auf für den sie von zu im auch",
  fr: "le la les et est une des dans pour que qui pas vous sur avec du au",
  es: "el la los las y es una que en por para con del se no su más",
  it: "il la e è di che un una per non con sono del della si gli",
  pt: "o a os as e é um uma que não para com do da em se mais",
  nl: "de het een en is van dat niet op te met voor zijn je ook",
};

/** The language of a text ("en"), or "" when nothing tells it. */
export function languageOf(text) {
  const letters = text.replace(/[^\p{L}]/gu, "");
  for (const [language, script] of SCRIPTS) {
    const all = new RegExp(script.source, `${script.flags}g`);
    // A few foreign words in an English text do not change its language.
    if ((letters.match(all) || []).length > letters.length * (language === "uk" ? 0.02 : 0.3)) return language;
  }
  const words = text.toLowerCase().match(/\p{L}+/gu)?.slice(0, 400) || [];
  let best = "", most = 0;
  for (const [language, list] of Object.entries(WORDS)) {
    const known = new Set(list.split(" "));
    const many = words.filter((word) => known.has(word)).length;
    if (many > most) [best, most] = [language, many];
  }
  return most >= Math.max(1, words.length * 0.08) ? best : "";
}

/** macOS lists joke and robot voices among the real ones, some of them first. */
const ODD = /^(albert|bad news|bahh|bells|boing|bubbles|cellos|eddy|flo|fred|good news|grandma|grandpa|jester|junior|kathy|organ|ralph|reed|rocko|sandy|shelley|superstar|trinoids|whisper|wobble|zarvox)\b/i;

/** The voice to read `language` with, or null: only ever one that speaks on this computer. */
export function voiceFor(voices, language, mine = "en-US") {
  const own = mine.toLowerCase().replace("_", "-");
  const wanted = language || own.split("-")[0];
  let best = null, most = -1;
  for (const voice of voices) {
    const speaks = voice.lang.toLowerCase().replace("_", "-");
    if (voice.localService !== true || speaks.split("-")[0] !== wanted) continue;
    const points = (ODD.test(voice.name) ? 0 : 16) + (voice.default ? 8 : 0)
      + (/premium|enhanced|natural|siri/i.test(voice.name) ? 4 : 0) + (speaks === own ? 2 : 0);
    if (points > most) [best, most] = [voice, points];
  }
  return best;
}

/** An answer as it is said: no code, no source numbers, no web addresses, no marks. */
export function asSpoken(html) {
  const page = new DOMParser().parseFromString(html, "text/html");
  for (const node of page.querySelectorAll("pre, button, svg, img, script, style, sup, .code-copy")) node.remove();
  for (const node of page.querySelectorAll("p, li, h1, h2, h3, h4, h5, h6, tr, blockquote, br")) node.append("\n");
  for (const node of page.querySelectorAll("td, th")) node.append(", ");
  return tidy(page.body.textContent);
}

export function tidy(text) {
  return text
    .replace(/(?:,?\s*\[\d+(?:\s*,\s*\d+)*\])+/g, "")
    .replace(/https?:\/\/\S+/g, "")
    .replace(/[*_#`|]+/g, " ")
    .replace(/\p{Extended_Pictographic}\ufe0f?/gu, "")
    .split("\n").map((line) => line.replace(/\s+/g, " ").replace(/ ([.,;:!?])/g, "$1").replace(/,\s*$/, "").trim())
    .filter((line) => /[\p{L}\p{N}]/u.test(line));
}

const LONGEST = 220;
const BITS = 12;

/**
 * Short enough pieces that stopping is at once and no browser gives up halfway. ``joined`` says
 * up to how long sentences are said in one go. With 0 each stands alone, but for bits like "Dr.".
 */
export function pieces(lines, joined = LONGEST) {
  const all = [];
  for (const line of lines) {
    let piece = "";
    for (const sentence of line.match(/.+?(?:[.!?]+["')\]]*(?=\s|$)|[。！？।]+["')\]]*|$)/gu) || [line]) {
      if (piece && piece.length + sentence.length > joined && (joined || piece.trim().length > BITS)) { all.push(piece.trim()); piece = ""; }
      piece += sentence;
      while (piece.length > LONGEST * 2) {
        const cut = piece.lastIndexOf(" ", LONGEST) > 0 ? piece.lastIndexOf(" ", LONGEST) : LONGEST;
        all.push(piece.slice(0, cut).trim());
        piece = piece.slice(cut);
      }
    }
    if (piece.trim()) all.push(piece.trim());
  }
  return all;
}

let reading = null;
/* What is being said: { id, parts, at, voice, whole, resting }. ``parts`` grows while an answer is
   still being written, ``at`` is the one being said now. */
let now = null;
//: The answer that is being written, read along as it comes: { key, skipped }.
let along = null;
//: What Neo says between, such as a question. The answer is still to come, whatever becomes of it.
export const BETWEEN = "ask";
//: Kept while they are spoken: Chrome forgets one nobody holds, and then never says it is done.
let held = [];
const listeners = new Set();
function set(next) {
  reading = next;
  for (const listener of listeners) listener();
}

/** Which message is being read: its id, or null. */
export function useReading() {
  return useSyncExternalStore((listener) => { listeners.add(listener); return () => listeners.delete(listener); }, () => reading, () => null);
}

export const canReadAloud = () => typeof window !== "undefined" && "speechSynthesis" in window;

/** Some browsers only know their voices a moment after they were first asked. */
function voicesOf(synth) {
  const now = synth.getVoices();
  if (now.length) return Promise.resolve(now);
  return new Promise((resolve) => {
    const done = () => { clearTimeout(late); synth.removeEventListener?.("voiceschanged", done); resolve(synth.getVoices()); };
    const late = setTimeout(done, 1500);
    synth.addEventListener?.("voiceschanged", done);
  });
}

export function stopReading() {
  if (along && reading !== BETWEEN) along.skipped = true;
  if (!canReadAloud() || reading === null) return;
  held = [];
  now = null;
  set(null);
  window.speechSynthesis.cancel();
}

/** Says the parts from ``from`` on. What a browser still reports of older ones counts for nothing. */
function say(from) {
  const mine = now;
  const fresh = mine.parts.slice(from).map((part, index) => {
    const spoken = new SpeechSynthesisUtterance(part);
    spoken.voice = mine.voice;
    spoken.lang = mine.voice.lang;
    const over = (failed) => {
      if (now !== mine || !held.includes(spoken)) return;
      mine.at = from + index + 1;
      held = held.filter((one) => one !== spoken);
      if (failed || (mine.whole && mine.at >= mine.parts.length)) stopSaying(mine);
    };
    spoken.onstart = () => { if (now === mine) mine.sounds = true; };
    spoken.onend = () => over(false);
    spoken.onerror = () => over(true);
    return spoken;
  });
  held = [...held, ...fresh];
  for (const spoken of fresh) window.speechSynthesis.speak(spoken);
}

function stopSaying(mine) {
  if (now !== mine) return;
  held = [];
  now = null;
  set(null);
}

/** Silent for a moment, because somebody speaks. */
export function restReading() {
  if (!now || now.resting) return;
  now.resting = true;
  now.sounds = false;
  held = [];
  window.speechSynthesis.cancel();
}

/** On from the beginning of the sentence it was silenced in. */
export function goOnReading() {
  if (!now?.resting) return;
  now.resting = false;
  if (now.whole && now.at >= now.parts.length) stopSaying(now);
  else say(now.at);
}

export const isReading = () => reading !== null;
/** Whether it can be heard already: a voice takes a moment to begin. */
export const sounds = () => Boolean(now?.sounds);

/** The words being read about now. */
export const wordsBeingRead = () => (now ? now.parts.slice(Math.max(0, now.at - 1), now.at + 2).join(" ") : "");

const noVoice = (voices) => (voices.some((one) => one.localService)
  ? "This computer has no voice for the language of this answer. You can add one in its settings, under spoken content or speech."
  : "This browser has no voice of this computer to read with. Try another browser.");

/** Read ``lines`` aloud. Resolves to why it cannot, in words, or to "". */
export async function readLines(id, lines) {
  const skipped = along?.skipped;
  stopReading();
  if (along && id === BETWEEN) along.skipped = skipped;
  if (!lines.length) return "There is nothing in this answer to read aloud.";
  set(id);
  const voices = await voicesOf(window.speechSynthesis);
  if (reading !== id) return "";
  const voice = voiceFor(voices, languageOf(lines.join(" ")), navigator.language);
  if (!voice) {
    set(null);
    return noVoice(voices);
  }
  now = { id, parts: pieces(lines), at: 0, voice, whole: true, resting: false };
  say(0);
  return "";
}

/** Read ``html`` aloud. Resolves to why it cannot, in words, or to "". */
export const readAloud = (id, html) => readLines(id, asSpoken(html));

/** A new answer is on its way: what was read along of the one before is over. */
export function expectAnswer(key) {
  if (along?.key === key) return;
  if (along && now?.id === along.key) stopReading();
  along = { key, skipped: false };
}

/** Which of ``parts`` are still to be said, and whether what was said still stands. */
export function whatIsNew(said, parts) {
  let same = 0;
  while (same < said.length && said[same] === parts[same]) same += 1;
  return { same, changed: same < said.length };
}

/**
 * Read an answer along while it is written, a sentence at a time. ``id`` is the finished
 * message, or null as long as more is to come: then the last sentence waits, it may go on.
 * An answer that was put differently in the end is read on from where it differs.
 */
export async function readAlong(html, id = null) {
  if (!along && id !== null) along = { key: id, skipped: false };
  if (!along || along.skipped) return;
  const mine = along;
  const lines = asSpoken(html);
  const parts = id === null ? pieces(lines, 0).slice(0, -1) : pieces(lines, 0);
  if (!parts.length) return;
  if (now?.id !== mine.key) {
    if (mine.waiting) { mine.waiting = { html, id }; return; }
    if (reading !== null) { // another answer, read by its button
      held = [];
      now = null;
      window.speechSynthesis.cancel();
    }
    mine.waiting = { html, id };
    set(mine.key);
    const voices = await voicesOf(window.speechSynthesis);
    const latest = mine.waiting;
    mine.waiting = null;
    if (along !== mine || mine.skipped || reading !== mine.key) return;
    const voice = voiceFor(voices, languageOf(lines.join(" ")), navigator.language);
    if (!voice) { mine.skipped = true; set(null); return; }
    now = { id: mine.key, parts: [], at: 0, voice, whole: false, resting: false };
    readAlong(latest.html, latest.id);
    return;
  }
  const { same, changed } = whatIsNew(now.parts, parts);
  if (changed && id === null) return; // it may still settle
  if (changed) {
    const from = Math.min(same, now.at);
    held = [];
    window.speechSynthesis.cancel();
    now = { ...now, parts, at: from };
  } else {
    now.parts = parts;
  }
  if (id !== null) {
    now.whole = true;
    now.id = id;
    along = null;
    set(id);
    if (now.at >= parts.length) { stopSaying(now); return; }
  }
  if (!now.resting) say(changed ? now.at : same);
}

if (typeof window !== "undefined") window.addEventListener?.("pagehide", stopReading);
