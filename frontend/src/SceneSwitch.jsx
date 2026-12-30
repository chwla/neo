/**
 * The name of the scene Neo stands in, with a step to the next one either way.
 *
 * Only on an empty chat, where the scene is what there is to look at. It keeps
 * the choice the same way Settings > Appearance does, but after a pause: people
 * step through several to see them, and only the one they stop at is worth a
 * write. A write that fails puts back the scene that is stored.
 */

import { useEffect, useRef } from "react";

import { api } from "./api.js";
import { BACKGROUNDS, applyBackground } from "./backgrounds/index.js";

const SCENES = BACKGROUNDS.filter((scene) => scene.id !== "none");

export default function SceneSwitch({ background, onChange }) {
  const saved = useRef(background);
  const timer = useRef(0);
  const at = SCENES.findIndex((scene) => scene.id === background);

  useEffect(() => () => window.clearTimeout(timer.current), []);

  function show(id) {
    applyBackground(id);
    onChange(id);
  }

  function step(by) {
    const next = SCENES[(at + by + SCENES.length) % SCENES.length].id;
    show(next);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => {
      api.updateAppearanceConfig({ background: next })
        .then(() => { saved.current = next; }, () => show(saved.current));
    }, 600);
  }

  if (at < 0) return null;
  return (
    <div className="scene-switch" role="group" aria-label="Scene">
      <button type="button" onClick={() => step(-1)} aria-label="Previous scene" title="Previous scene">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m15 6-6 6 6 6" /></svg>
      </button>
      <span aria-live="polite">{SCENES[at].name}</span>
      <button type="button" onClick={() => step(1)} aria-label="Next scene" title="Next scene">
        <svg viewBox="0 0 24 24" aria-hidden="true"><path d="m9 6 6 6-6 6" /></svg>
      </button>
    </div>
  );
}
