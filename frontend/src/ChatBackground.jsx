/**
 * The animated layer behind the whole window.
 *
 * Mounted as the first child of `.neo-main`, which is the chat view's own
 * element -- Projects, Tasks, Calendar and the rest are siblings of it rather
 * than children, so scoping the background to the chat costs nothing and
 * cannot leak into them by accident.
 *
 * Where it is mounted and how far it reaches are two different questions: the
 * layer is fixed to the viewport (`.chat-bg-layer`), so it paints the full
 * window from here -- behind the sidebar and the composer, which stand in it as
 * solid objects -- while still mounting and unmounting with the chat view alone.
 *
 * Two canvases where the effect needs two. The marks canvas is the effect; the
 * diffusion canvas beneath it is the same frame reduced and spread: the glow
 * around the marks of a sparse field. Gradient paints a broad field on its own and gets one canvas -- and
 * no `has-wash`, so the stylesheet's continuous wash stays off for it too. The
 * engine owns whichever canvases are there.
 *
 * Not mounted inside `.neo-shell`: that rule set clamps every direct child to
 * 860px and centres it, and a child of a scroller is the wrong place to hang a
 * layer that has to stay still while the transcript moves.
 *
 * "none" returns null rather than rendering an idle canvas, so a profile that
 * has not asked for motion pays nothing at all -- no element, no context, no
 * observers, no loop.
 */

import { memo, useEffect, useRef, useState } from "react";

import { effectById } from "./backgrounds/effects.js";
import { intensityById } from "./backgrounds/index.js";
import { createEngine } from "./backgrounds/engine.js";
import { subscribeFieldPulse } from "./fieldPulse.js";
import {
  fieldRests, isGenerating, noteFrameInterval, renderTier, subscribeFieldRests, subscribeRenderTier,
} from "./performance.js";

const isLight = () => renderTier() === "light";

//: What a browser without WebGL gets in place of a background that needs it.
const WITHOUT_WEBGL = "gradient";

function ChatBackground({ background, intensity, calm = false }) {
  const hostRef = useRef(null);
  const canvasRef = useRef(null);
  const bloomRef = useRef(null);
  const engineRef = useRef(null);
  const calmRef = useRef(calm);
  const [refused, setRefused] = useState(null);
  const effect = effectById(refused && refused === background ? WITHOUT_WEBGL : background);

  useEffect(() => {
    if (!effect || !hostRef.current || !canvasRef.current) return undefined;
    const engine = createEngine(canvasRef.current, hostRef.current, {
      effect,
      intensity: intensityById(intensity),
      bloom: bloomRef.current,
      calm: calmRef.current,
      // The render tier (performance.js): Light stills the field, and the loop
      // reports its frame intervals so Auto can tell a device that cannot keep up.
      isLight,
      subscribeTier: subscribeRenderTier,
      onFrameInterval: noteFrameInterval,
      isBusy: isGenerating,
      isResting: fieldRests,
      subscribeResting: subscribeFieldRests,
      onUnsupported: () => setRefused(effect.id),
    });
    engineRef.current = engine;
    const unsubscribe = subscribeFieldPulse(() => engine.pulse());
    //: The cleanup is the whole contract with StrictMode, which mounts this
    //: twice in development. It also runs on every change of effect or
    //: intensity, because both are in the dependency list -- switching
    //: backgrounds tears the old engine down before building the new one
    //: rather than leaving its loop running against the same canvas.
    return () => {
      unsubscribe();
      engineRef.current = null;
      engine.destroy();
    };
  }, [effect, intensity]);

  // Not a reason to build the engine again: the scene only steps back.
  useEffect(() => {
    calmRef.current = calm;
    engineRef.current?.setCalm(calm);
  }, [calm]);

  if (!effect) return null;

  //: One condition governs both halves of the field. An effect that declares a
  //: gain is one whose marks are too sparse to be a backdrop on their own, so it
  //: needs the diffusion buffer *and* the continuous wash underneath. Gradient
  //: declares none because it is already a broad moving field -- washing it
  //: again would lay a second gradient under the one the user chose.
  const sparse = effect.bloom > 1;

  return (
    <div
      className={`chat-bg-layer${sparse ? " has-wash" : ""}${calm ? " is-calm" : ""}`}
      ref={hostRef}
      aria-hidden="true"
    >
      {/* Under the marks, and first in the DOM for that reason: the low
          resolution buffer the engine reduces each frame into, stretched back
          over the field by the compositor. See the note on the diffusion pass
          in `engine.js` for the measurements that make it necessary.

          Mounted only for an effect that asked for a gain. Waves covers enough
          of the field to be a backdrop on its own, so it gets no second canvas
          and no reduction rather than an element the engine would skip. */}
      {sparse && <canvas className="chat-bg-diffusion" ref={bloomRef} />}
      {/* Keyed by effect, because a canvas that has once been drawn on in 2D
          can never be given a WebGL context, nor the other way round. */}
      <canvas className="chat-bg-marks" key={effect.id} ref={canvasRef} />
    </div>
  );
}

// Streaming changes the surrounding chat much more often than either setting.
// The engine owns its canvas; reconciling these elements cannot advance it.
export default memo(ChatBackground);
