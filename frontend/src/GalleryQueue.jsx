import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { placed, timeLeft } from "./localAi.js";
import "./galleryQueue.css";

const LOOK_EVERY_MS = 2000;

const WAITING = {
  busy: "Waiting while the model is busy with something else.",
  memory: "Waiting until there is enough free memory.",
};

/** The pictures being described, followed only while they move and the page is seen. */
export function usePictureQueue() {
  const [queue, setQueue] = useState(null);
  const turn = useRef(0);

  /* The newest question wins: an answer that was on its way when Stop was pressed
     would otherwise put the old state back. */
  const ask = useCallback(async (call = api.galleryQueue) => {
    const mine = (turn.current += 1);
    const found = await call();
    if (mine === turn.current) setQueue(found);
  }, []);

  const moving = Boolean(queue) && queue.state !== "idle";
  useEffect(() => {
    const look = () => { if (!document.hidden) ask().catch(() => {}); };
    look();
    document.addEventListener("visibilitychange", look);
    return () => document.removeEventListener("visibilitychange", look);
  }, [ask]);
  useEffect(() => {
    if (!moving) return undefined;
    let asking = false;
    const timer = setInterval(() => {
      if (asking || document.hidden) return;
      asking = true;
      ask().catch(() => {}).finally(() => { asking = false; });
    }, LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [ask, moving]);

  return [queue, ask];
}

/** Where the pictures go: the model, and whether that is on this computer. */
export function looksWith(queue) {
  if (!queue?.model) return "";
  return queue.on_this_computer
    ? placed(`Uses ${queue.model} on this computer.`)
    : `Pictures are sent to ${queue.model} (${queue.provider}).`;
}

export function headline({ state, done, total, stopped, failed }) {
  if (state === "idle") {
    const left = stopped + failed;
    return left ? `${left} picture${left === 1 ? " has" : "s have"} no description` : "";
  }
  return total === 1 ? "Describing your picture" : `Describing pictures: ${done} of ${total} done`;
}

/** What to say before "Describe now", when it costs something the person would notice. */
export function beforeStart(queue) {
  if (!queue.on_this_computer) {
    return `The pictures will be sent to ${queue.model} (${queue.provider}).`;
  }
  return queue.unloads_chat
    ? `${queue.model} needs the memory your chat model is using, so your next answer in chat will start later.`
    : "";
}

export function PictureQueue({ queue, ask, onError }) {
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const title = queue ? headline(queue) : "";
  if (!title) return null;
  const idle = queue.state === "idle";
  const before = beforeStart(queue);

  async function run(call) {
    setAsking(false);
    setBusy(true);
    try {
      await ask(call);
      onError("");
    } catch (err) {
      onError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const notes = asking ? before : [
    queue.state === "waiting" ? WAITING[queue.why] : "",
    looksWith(queue),
    queue.seconds_left ? `${timeLeft(queue.seconds_left).replace(/^./, (first) => first.toUpperCase())}.` : "",
  ].filter(Boolean).join(" ");

  return (
    <section className="gal-queue" aria-label="Picture descriptions">
      <div className="gal-queue-text">
        <strong>{title}</strong>
        <span role="status">{notes}</span>
      </div>
      <div className="gal-queue-actions">
        {asking ? (
          <>
            <button className="gal-btn primary" type="button" disabled={busy} onClick={() => run(api.describeGallery)}>
              {queue.on_this_computer ? "Describe now" : "Send and describe"}
            </button>
            <button className="gal-btn" type="button" onClick={() => setAsking(false)}>Cancel</button>
          </>
        ) : (
          <>
            {queue.model && (idle || !queue.asked) ? (
              <button className="gal-btn" type="button" disabled={busy}
                onClick={() => (before ? setAsking(true) : run(api.describeGallery))}>
                Describe now
              </button>
            ) : null}
            {idle ? null : (
              <button className="gal-btn" type="button" disabled={busy} onClick={() => run(api.stopGallery)}>Stop</button>
            )}
          </>
        )}
      </div>
      {idle || queue.total < 2 ? null : (
        <div className="gal-queue-bar" role="progressbar" aria-label="Pictures described"
          aria-valuenow={queue.done} aria-valuemin={0} aria-valuemax={queue.total}>
          <span style={{ transform: `scaleX(${queue.done / queue.total})` }} />
        </div>
      )}
    </section>
  );
}
