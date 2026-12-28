/**
 * One word from the conversation to the background: something was just sent.
 *
 * The background answers in its own way, a ring through the galaxy, a gust
 * through the petals. It is a set of listeners rather than React state because
 * nothing on screen but the canvas changes, and sending has to stay the fastest
 * thing in the interface.
 */

const listeners = new Set();

export function pulseField() {
  for (const listener of [...listeners]) listener();
}

export function subscribeFieldPulse(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}
