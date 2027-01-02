import { useEffect, useRef } from "react";

import { api } from "./api.js";
import { openModalCount } from "./modalStack.js";
import {
  BRING_HEIGHT, FRESH_AFTER_MS, HOME_HEIGHT, TALL_HEIGHT, drag, heldByDesk, leadsOutside, openOutside, putAway, setHeight,
} from "./smallWindow.js";

/**
 * The strip above the small window's chat: drag it, begin anew, go on in the browser, put it away.
 */
export function SmallWindowBar({ title, inChat, chatId, onBack, onNewChat }) {
  return (
    <header className="small-bar" onMouseDown={drag}>
      {inChat ? <span className="small-bar-title">{title}</span> : (
        <button type="button" className="small-bar-act" onClick={onBack}>Back to the chat</button>
      )}
      {chatId ? (
        <>
          <button type="button" className="small-bar-act" onClick={onNewChat}>New chat</button>
          <button type="button" className="small-bar-act" onClick={() => {
            openOutside(`/chats/${chatId}`);
            putAway();
          }}>
            Open in Neo
          </button>
        </>
      ) : null}
      <button type="button" className="small-bar-close" onClick={() => putAway()} aria-label="Close" title="Close (Esc)">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" /></svg>
      </button>
    </header>
  );
}

/**
 * What the small window does besides showing the chat.
 *
 * `tall`: there is something to read, so it needs its full height. `brings`: something stands
 * above the message box, which needs a little more. `onAsked` runs each time the
 * person calls for it, with `{ text, app, why }` of what they had selected, once that is known,
 * and `stale` when the last word in it was long ago. `anew` is the call itself, before that.
 */
export function useSmallWindow({ on, tall, brings, onAsked }) {
  const asked = useRef(onAsked);
  asked.current = onAsked;
  const lastUse = useRef(Date.now());

  useEffect(() => {
    if (!on) return undefined;
    document.documentElement.dataset.small = heldByDesk() ? "held" : "own";
    let latest = 0;
    const call = (first) => {
      const mine = latest += 1;
      const stale = !first && Date.now() - lastUse.current > FRESH_AFTER_MS;
      lastUse.current = Date.now();
      asked.current({ stale, anew: true });
      api.deskTaken().then((found) => {
        if (mine === latest && (found.text || found.why)) asked.current({ ...found, stale: false });
      }).catch(() => { /* the window works without it */ });
    };
    const again = () => call(false);
    const used = () => { lastUse.current = Date.now(); };
    const click = (event) => {
      const address = leadsOutside(event, window.location.href);
      if (!address) return;
      event.preventDefault();
      openOutside(address);
    };
    const key = (event) => {
      // Something open in it closes first, and what listens closer to the key goes before this.
      if (event.key === "Escape" && !event.defaultPrevented && openModalCount() === 0) putAway();
    };
    window.addEventListener("neo-ask", again);
    window.addEventListener("keydown", used, true);
    window.addEventListener("keydown", key);
    if (heldByDesk()) document.addEventListener("click", click);
    call(true);
    return () => {
      latest = -1;
      delete document.documentElement.dataset.small;
      window.removeEventListener("neo-ask", again);
      window.removeEventListener("keydown", used, true);
      window.removeEventListener("keydown", key);
      document.removeEventListener("click", click);
    };
  }, [on]);

  useEffect(() => {
    if (on) setHeight(tall ? TALL_HEIGHT : brings ? BRING_HEIGHT : HOME_HEIGHT);
  }, [on, tall, brings]);
}
