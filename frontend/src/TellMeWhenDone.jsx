import { useEffect, useState } from "react";

import { NOTIFY_STORAGE_KEY, notificationsEnabled } from "./BackgroundTurnToast.jsx";

const OFFERED_KEY = "neo-notify-offered";
//: Shorter waits are watched to the end anyway.
export const LONG_WAIT_MS = 40_000;
//: On the screen this long, it was seen, answered or not.
const SEEN_MS = 3_000;

function neverAgain() {
  try { localStorage.setItem(OFFERED_KEY, "1"); } catch { /* asked again another time */ }
}

/** Whether it is worth asking: not on yet, not asked before, and the browser would let us. */
export function mayOffer(env = globalThis) {
  try {
    return typeof env.Notification !== "undefined"
      && env.Notification.permission !== "denied"
      && !notificationsEnabled(env.localStorage)
      && !env.localStorage?.getItem(OFFERED_KEY);
  } catch {
    return false;
  }
}

/** Ask the browser, from the click that says yes. Resolves to whether Neo may notify now. */
export async function switchOnNotices(env = globalThis) {
  const answer = env.Notification.permission === "granted"
    ? "granted"
    : await Promise.resolve(env.Notification.requestPermission()).catch(() => "denied");
  if (answer !== "granted") return false;
  try {
    env.localStorage.setItem(NOTIFY_STORAGE_KEY, "1");
  } catch {
    return false;
  }
  return true;
}

/**
 * Asked once, at the first long wait, because that is when somebody wants it.
 *
 * `since` is when the work began. The line keeps to its place until it is answered or the
 * work is over; either way it is not asked again.
 */
export default function TellMeWhenDone({ since }) {
  const [shown, setShown] = useState(false);
  const [said, setSaid] = useState("");

  useEffect(() => {
    if (!since || !mayOffer()) return undefined;
    const timer = setTimeout(() => setShown(true), Math.max(0, since + LONG_WAIT_MS - Date.now()));
    return () => clearTimeout(timer);
  }, [since]);
  useEffect(() => {
    if (!shown) return undefined;
    const timer = setTimeout(neverAgain, SEEN_MS);
    return () => clearTimeout(timer);
  }, [shown]);

  if (!shown) return null;
  if (said) return <p className="tell-me" role="status">{said}</p>;
  return (
    <p className="tell-me" role="status">
      <span>This takes a while. Shall Neo tell you when it is done?</span>
      <button type="button" className="ahead-word is-main" onClick={async () => {
        neverAgain();
        setSaid(await switchOnNotices()
          ? "Neo tells you. You can switch it off in Settings."
          : "Your browser does not let Neo notify you. You can change that in its site settings.");
      }}>Yes, tell me</button>
      <button type="button" className="ahead-word" onClick={() => { neverAgain(); setShown(false); }}>No</button>
    </p>
  );
}
