/**
 * How much the interface spends on drawing: the render tier.
 *
 * Independent of the model. A weak browser on a fast cloud provider still
 * benefits from a still background, and a fast browser in front of a slow local
 * model is told about the model in Settings, not by the page dimming itself.
 *
 * One preference drives both tiers (Settings → General → Performance): Light
 * and Full fix this one too, and are authoritative. Auto resolves it here, in
 * order:
 *
 *  1. The system asks for less: reduced motion or reduced transparency.
 *  2. Measured: the animated background's frames arrived late (the 75th
 *     percentile interval above 25 ms) for ten seconds running. Remembered on
 *     this device for a day, then measured again. A still background has no
 *     frames to measure, so recovery cannot be watched for in the same session
 *     without switching back and forth; a day is the same hysteresis the
 *     model's tier uses.
 *  3. A coarse prior: four or fewer processor threads.
 *
 * Light means one still frame of the background instead of an animation, nothing
 * sliding or fading in over it (`[data-render="light"]` in index.css) and no idle
 * download of panels nobody has opened yet. Nothing is hidden or removed.
 */

const MEASURED_KEY = "neo.render.measured";
const SLOW_P75_MS = 25;
const SLOW_SECONDS = 10;
const REMEASURE_MS = 24 * 3600 * 1000;
//: Longer gaps are a hidden tab, a resize or a debugger, not a slow device.
const MAX_INTERVAL_MS = 150;
const PRIOR_MAX_THREADS = 4;

const listeners = new Set();
const restListeners = new Set();
let mode = "auto";
let measuredLight = readMeasured();
let generating = false;
let tier = "full";
let reason = "default";

// The current one-second window of frame intervals.
let intervals = [];
let windowStart = null;
let slowSeconds = 0;

function media(query) {
  try {
    return typeof matchMedia === "function" && matchMedia(query).matches;
  } catch {
    return false;
  }
}

function storage() {
  try {
    return typeof localStorage === "undefined" ? null : localStorage;
  } catch {
    return null;
  }
}

function readMeasured(now = Date.now()) {
  try {
    const raw = JSON.parse(storage()?.getItem(MEASURED_KEY) || "null");
    return Boolean(raw && raw.tier === "light" && now - Number(raw.at) < REMEASURE_MS);
  } catch {
    return false;
  }
}

/** Pure: the tier and why, from what is known. Exported for tests. */
export function resolveRenderTier({
  mode: chosen = "auto",
  reducedMotion = false,
  reducedTransparency = false,
  measured = false,
  threads = 0,
} = {}) {
  if (chosen === "light" || chosen === "full") return { tier: chosen, reason: "chosen" };
  if (reducedMotion) return { tier: "light", reason: "reduced_motion" };
  if (reducedTransparency) return { tier: "light", reason: "reduced_transparency" };
  if (measured) return { tier: "light", reason: "slow_frames" };
  if (threads > 0 && threads <= PRIOR_MAX_THREADS) return { tier: "light", reason: "few_threads" };
  return { tier: "full", reason: "default" };
}

function recompute() {
  const next = resolveRenderTier({
    mode,
    reducedMotion: media("(prefers-reduced-motion: reduce)"),
    reducedTransparency: media("(prefers-reduced-transparency: reduce)"),
    measured: measuredLight,
    threads: typeof navigator === "undefined" ? 0 : Number(navigator.hardwareConcurrency) || 0,
  });
  reason = next.reason;
  if (typeof document !== "undefined") document.documentElement.dataset.render = next.tier;
  if (next.tier === tier) return;
  tier = next.tier;
  for (const listener of [...listeners]) listener(tier);
}

export function renderTier() {
  return tier;
}

export function renderStatus() {
  return { tier, reason };
}

/** Called with whatever the server holds for this profile, and on every change. */
export function setPerformanceMode(next) {
  mode = next === "light" || next === "full" ? next : "auto";
  recompute();
  for (const listener of [...restListeners]) listener();
}

export function subscribeRenderTier(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** True while any reply is being written: optional downloads wait for it. */
export function setGenerating(value) {
  if (generating === Boolean(value)) return;
  generating = Boolean(value);
  for (const listener of [...restListeners]) listener();
}

export function isGenerating() {
  return generating;
}

/**
 * Whether the background should hold still for the reply being written.
 *
 * Anything that moves makes the graphics chip redraw the window, and a model on
 * this computer writes on the same chip. Measured on a MacBook M5, a moving
 * background took up to a fifth of the writing speed and a still one took none.
 * Full keeps it moving.
 */
export function fieldRests() {
  return generating && mode !== "full";
}

export function subscribeFieldRests(listener) {
  restListeners.add(listener);
  return () => restListeners.delete(listener);
}

/**
 * One animation frame's interval from the background engine's own loop, so
 * measuring costs no second loop. Only counted while Auto is drawing in full.
 */
export function noteFrameInterval(interval, now) {
  if (mode !== "auto" || tier !== "full" || measuredLight) return;
  if (!(interval > 0) || interval > MAX_INTERVAL_MS) return;
  if (windowStart === null || now - windowStart > 3000) {
    // A gap (hidden tab, paused loop) starts the count again.
    if (windowStart !== null) slowSeconds = 0;
    windowStart = now;
    intervals = [];
  }
  intervals.push(interval);
  if (now - windowStart < 1000) return;
  const sorted = intervals.slice().sort((a, b) => a - b);
  const p75 = sorted[Math.min(sorted.length - 1, Math.floor(sorted.length * 0.75))];
  slowSeconds = p75 > SLOW_P75_MS ? slowSeconds + 1 : 0;
  windowStart = now;
  intervals = [];
  if (slowSeconds < SLOW_SECONDS) return;
  measuredLight = true;
  try {
    storage()?.setItem(MEASURED_KEY, JSON.stringify({ tier: "light", at: Date.now() }));
  } catch {
    // Not remembered across reloads; still applied for this one.
  }
  recompute();
}

/** For tests: forget everything learned. */
export function resetRenderTier() {
  mode = "auto";
  measuredLight = false;
  generating = false;
  intervals = [];
  windowStart = null;
  slowSeconds = 0;
  tier = "full";
  reason = "default";
  try {
    storage()?.removeItem(MEASURED_KEY);
  } catch {
    // Nothing stored.
  }
  recompute();
}

function watch(query) {
  try {
    if (typeof matchMedia !== "function") return;
    const list = matchMedia(query);
    list.addEventListener?.("change", recompute);
  } catch {
    // An engine without the query keeps the default.
  }
}

watch("(prefers-reduced-motion: reduce)");
watch("(prefers-reduced-transparency: reduce)");
recompute();
