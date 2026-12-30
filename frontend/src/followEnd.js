/** As close to the end as this still counts as being there. */
const NEAR = 24;
/** What opens within this long after a click was opened by it. */
const OPENS_MS = 500;

/**
 * Keeps the end of a chat in view while it grows, until the person scrolls up to read.
 *
 * ``box`` scrolls and ``lines`` is what grows in it. Going back to the end follows it again.
 * What the person opens or edits themselves stays where it is: only what Neo adds is followed.
 * ``onAway`` hears whether the end is out of sight.
 */
export function followEnd(box, lines, onAway, { Observer = ResizeObserver, now = () => performance.now() } = {}) {
  let following = true;
  let opened = -Infinity;
  let away = false;
  const end = () => box.scrollHeight - box.clientHeight;
  let top = box.scrollTop;
  let most = end();
  const seen = () => {
    top = box.scrollTop;
    most = end();
    const far = !following && most - top > NEAR * 5;
    if (far !== away) onAway(away = far);
  };
  const editing = () => {
    const field = box.ownerDocument.activeElement;
    return Boolean(field?.matches?.("textarea, input") && lines.contains(field));
  };
  const grew = () => {
    if (now() - opened < OPENS_MS || editing()) following = most - top <= NEAR && end() <= most;
    if (following && end() !== box.scrollTop) box.scrollTop = end();
    seen();
  };
  const moved = () => {
    // Shorter lines move the page up as well, which is not the person leaving.
    if (box.scrollTop < top && end() >= most) following = false;
    else if (end() - box.scrollTop <= NEAR) following = true;
    seen();
  };
  const clicked = (event) => {
    if (event.target.closest?.("summary, [aria-expanded]")) opened = now();
  };
  const observer = new Observer(grew);
  observer.observe(lines);
  observer.observe(box);
  box.addEventListener("scroll", moved, { passive: true });
  lines.addEventListener("click", clicked, true);
  return {
    toEnd() {
      following = true;
      opened = -Infinity;
      grew();
    },
    stop() {
      observer.disconnect();
      box.removeEventListener("scroll", moved);
      lines.removeEventListener("click", clicked, true);
    },
  };
}
