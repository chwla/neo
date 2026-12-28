/**
 * A new theme opens out from the card that was clicked.
 *
 * The browser holds a picture of the page as it was, the change is made at once
 * underneath, and the new page is uncovered in a growing circle. Without the API,
 * with reduced motion, or in Light rendering the change simply happens: this may
 * decorate a choice, never delay one.
 *
 * Nor may it swallow the next one. While the browser shows its pictures nothing
 * on the page can be hit, and a press lands on the root element instead. So a
 * press ends the animation, and the click is given to what lies under it.
 */

import { renderTier } from "./performance.js";

function handOn(root, transition) {
  const onDown = (event) => {
    if (event.target !== root) return;
    transition.skipTransition();
    root.addEventListener("click", (click) => {
      if (click.target !== root) return;
      const under = () => {
        const target = document.elementFromPoint(click.clientX, click.clientY)?.closest("button, a, input, select, textarea, label");
        target?.focus({ preventScroll: true });
        target?.click();
      };
      transition.finished.then(under, under);
    }, { once: true });
  };
  root.addEventListener("pointerdown", onDown);
  return () => root.removeEventListener("pointerdown", onDown);
}

export function reveal(point, change) {
  const root = document.documentElement;
  const still = renderTier() === "light"
    || (typeof matchMedia === "function" && matchMedia("(prefers-reduced-motion: reduce)").matches);
  if (still || typeof document.startViewTransition !== "function") {
    change();
    return;
  }
  const x = point?.x ?? innerWidth / 2;
  const y = point?.y ?? innerHeight / 2;
  const reach = Math.hypot(Math.max(x, innerWidth - x), Math.max(y, innerHeight - y));
  root.style.setProperty("--reveal-x", `${x}px`);
  root.style.setProperty("--reveal-y", `${y}px`);
  root.style.setProperty("--reveal-reach", `${reach}px`);
  root.classList.add("is-revealing");
  const transition = document.startViewTransition(change);
  //: A second choice made mid-way skips the first, which rejects its promises.
  transition.ready.catch(() => {});
  transition.updateCallbackDone.catch(() => {});
  const running = (reveal.running = transition);
  const release = handOn(root, transition);
  transition.finished.catch(() => {}).then(() => {
    release();
    if (reveal.running === running) root.classList.remove("is-revealing");
  });
}
