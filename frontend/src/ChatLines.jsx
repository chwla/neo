import { useImperativeHandle, useLayoutEffect, useRef, useState } from "react";

import { followEnd } from "./followEnd.js";

/** The messages of a chat, opened at the newest one and following it (``followEnd``). What it is in scrolls. */
export default function ChatLines({ chat, control, children }) {
  const lines = useRef(null);
  const follow = useRef(null);
  const [away, setAway] = useState(false);

  useLayoutEffect(() => {
    follow.current = followEnd(lines.current.parentElement, lines.current, setAway);
    return () => follow.current.stop();
  }, []);
  useLayoutEffect(() => follow.current.toEnd(), [chat]);
  // The message box lies over the end of the chat and grows with what is written in it: the
  // chat ends that much higher, so its last lines never stand behind the box.
  useLayoutEffect(() => {
    const box = document.querySelector(".chat-input-wrap");
    if (!box || typeof ResizeObserver !== "function") return undefined;
    const observer = new ResizeObserver(() => lines.current?.style.setProperty("--box-height", `${box.offsetHeight}px`));
    observer.observe(box);
    return () => observer.disconnect();
  }, []);
  useImperativeHandle(control, () => ({ toEnd: () => follow.current?.toEnd() }), []);

  const goToEnd = () => {
    const calm = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const box = lines.current.parentElement;
    box.scrollTo({ top: box.scrollHeight, behavior: calm ? "auto" : "smooth" });
  };

  return (
    <div className="chat-lines" ref={lines}>
      {children}
      {away && (
        <div className="chat-newest">
          <button type="button" aria-label="Go to the newest message" title="Go to the newest message" onClick={goToEnd}>
            <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M8 3v10M3.5 8.5 8 13l4.5-4.5" /></svg>
          </button>
        </div>
      )}
    </div>
  );
}
