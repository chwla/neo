/**
 * One still picture of a background, for its card in the picker.
 *
 * Drawn by the effect itself in the theme that is on, so a card can never show
 * something the background does not do. The field is drawn at a size of its own
 * and scaled down to the card, because an effect sizes its marks for a window
 * and a jellyfish drawn for 200 pixels would fill the card with one bell.
 *
 * The shader backgrounds share one WebGL context between them: browsers allow a
 * page only a handful, and seven cards must not take one from the background
 * that is running.
 */

import { effectById } from "./effects.js";
import { backgroundById, intensityById } from "./index.js";
import { readPalette } from "./palette.js";

const FIELD = { width: 1040, height: 520 };
//: The fields of fine marks are seen from closer, or their card looks empty.
const CLOSE = { width: 560, height: 280 };
const MOMENT = 6;
const STEP = 0.1;
//: How long one picture may hold a frame. The page it belongs to is being read.
const SLICE_MS = 5;

/**
 * Draws `cards` ([{ id, canvas }]) one to a frame and returns a function that
 * stops. Nothing is left running, and nothing is kept once the last is drawn.
 */
export function paintPreviews(cards, onPainted) {
  const palette = readPalette();
  const waiting = cards.slice();
  let bench = null;
  let current = null;
  let handle = 0;

  function gl() {
    if (!bench) {
      const canvas = document.createElement("canvas");
      canvas.width = FIELD.width / 2;
      canvas.height = FIELD.height / 2;
      bench = canvas.getContext("webgl", { antialias: false, depth: false, preserveDrawingBuffer: true });
    }
    return bench;
  }

  function begin({ id, canvas }) {
    const effect = effectById(id);
    const card = canvas.getContext("2d");
    if (!effect || !card) return null;
    const bright = backgroundById(id)?.bright;
    const field = bright ? FIELD : CLOSE;
    const intensity = intensityById(bright ? "medium" : "vivid");
    const shaded = effect.surface === "webgl";
    const context = shaded ? gl() : card;
    if (!context) return null;
    const instance = effect.create({ ...field, palette, intensity, gl: shaded ? context : null, dpr: () => 0.75 });
    return { id, canvas, card, shaded, context, instance, field, t: 0 };
  }

  /** Draws what fits in this frame. True once the picture is finished. */
  function draw(job) {
    const { canvas, card, shaded, context, instance, field } = job;
    if (shaded) {
      if (instance.failed?.()) return true;
      context.viewport(0, 0, context.drawingBufferWidth, context.drawingBufferHeight);
      context.clearColor(0, 0, 0, 0);
      context.clear(context.COLOR_BUFFER_BIT);
      instance.frame(context, 0, MOMENT);
      card.clearRect(0, 0, canvas.width, canvas.height);
      card.drawImage(context.canvas, 0, 0, canvas.width, canvas.height);
      return true;
    }
    //: A field needs a moment to look like itself: the first frame of the
    //: shooting stars has none.
    const started = performance.now();
    do {
      card.setTransform(canvas.width / field.width, 0, 0, canvas.height / field.height, 0, 0);
      card.globalCompositeOperation = "source-over";
      card.globalAlpha = 1;
      card.clearRect(0, 0, field.width, field.height);
      instance.frame(card, STEP, job.t);
      job.t += STEP;
    } while (job.t < MOMENT && performance.now() - started < SLICE_MS);
    return job.t >= MOMENT;
  }

  function step() {
    handle = 0;
    if (!current) {
      const next = waiting.shift();
      if (!next) {
        release();
        return;
      }
      current = begin(next);
    }
    if (current && (!current.instance.ready || current.instance.ready()) && draw(current)) {
      current.instance.destroy?.();
      onPainted?.(current.id);
      current = null;
    }
    handle = requestAnimationFrame(step);
  }

  function release() {
    current?.instance.destroy?.();
    current = null;
    bench?.getExtension("WEBGL_lose_context")?.loseContext();
    bench = null;
  }

  handle = requestAnimationFrame(step);
  return () => {
    if (handle) cancelAnimationFrame(handle);
    waiting.length = 0;
    release();
  };
}
