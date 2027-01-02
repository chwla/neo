import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { notificationsEnabled } from "./BackgroundTurnToast.jsx";
import { REMINDER_EVENT } from "./chatStream.js";
import { RING_SECONDS, ring, ringWanted } from "./chime.js";
import { showSystemNotification } from "./systemNotification.js";

const POLL_INTERVAL_MS = 30_000;
//: What became due longer ago is shown and does not ring: the page was only opened now.
const FRESH_MS = 90_000;

/** What a reminder says under its name: that it is time, or that it is coming up. */
export function whenItIs(item, now = Date.now()) {
  const late = now - Date.parse(item.occurrence_start);
  return late >= -60_000 && late < 15 * 60_000 ? "It's time" : late < 0 ? "Coming up on your calendar" : "It was time";
}

/** What to ring for: reminders not rung for yet that became due just now. */
export function toRing(items, seen, now = Date.now()) {
  return items.filter((item) => !seen.has(item.delivery_id) && !(now - Date.parse(item.fire_at) > FRESH_MS));
}

/** Whether what rings is still to be put away: in another tab, somebody may have stopped it. */
export function ringsOn(rung, items) {
  return rung.some((id) => items.some((item) => item.delivery_id === id));
}

/** With Neo open in two tabs, one of them rings. Resolves to what stops it, or null. */
async function ringHere(insists, locks = globalThis.navigator?.locks) {
  if (!locks) return ring(insists);
  return new Promise((resolve) => {
    locks.request("neo-ring", { ifAvailable: true }, async (mine) => {
      const stop = mine ? await ring(insists) : null;
      if (!stop) return resolve(null);
      return new Promise((over) => {
        const timer = setTimeout(over, insists ? RING_SECONDS * 1000 : 3_000);
        resolve(() => { stop(); clearTimeout(timer); over(); });
      });
    }).catch(() => resolve(null));
  });
}

/**
 * Shows calendar reminders and rings for them. The server says on the open chat connection
 * when one is due, so it is on time in a tab nobody looks at as well; the clock here is for
 * when that connection is down. Nothing reaches anybody while Neo is not open.
 */
export default function ReminderToast() {
  const [reminders, setReminders] = useState([]);
  const seen = useRef(new Set());
  const ringing = useRef(null);

  const quiet = useCallback(() => {
    ringing.current?.stop.then((stop) => stop?.());
    ringing.current = null;
  }, []);

  useEffect(() => {
    let timer = 0;
    let gone = false;
    async function poll() {
      window.clearTimeout(timer);
      let wait = POLL_INTERVAL_MS;
      try {
        const data = await api.calendarPendingReminders();
        if (gone) return;
        const next = data.reminders || [];
        wait = Math.min(wait, Math.max(200, (data.next_in ?? 30) * 1000 + 50));
        setReminders(next);
        const fresh = next.filter((item) => !seen.current.has(item.delivery_id));
        const loud = toRing(next, seen.current);
        for (const item of next) seen.current.add(item.delivery_id);
        if (ringing.current && !ringsOn(ringing.current.ids, next)) quiet();
        // A timer that is ringing goes on; what comes up meanwhile is shown beside it.
        const busy = ringing.current?.insists && Date.now() < ringing.current.until;
        if (busy) ringing.current.ids.push(...loud.filter((item) => item.insists).map((item) => item.delivery_id));
        if (loud.length && ringWanted() && !busy) {
          const insists = loud.some((item) => item.insists);
          quiet();
          const ids = loud.filter((item) => item.insists || !insists).map((item) => item.delivery_id);
          ringing.current = { ids, insists, until: Date.now() + RING_SECONDS * 1000, stop: ringHere(insists) };
        }
        // Permission is not asked for from here: a request that does not follow a click
        // is ignored, and on iOS refused. Where it was granted in Settings, and the
        // Desktop notifications switch there is still on, a system notification goes
        // out too; the in-app toast below shows every reminder anyway. Before the
        // switch was consulted, turning it off left reminders notifying regardless.
        const notify = notificationsEnabled();
        for (const item of notify ? fresh : []) {
          await showSystemNotification(item.event_title, {
            body: whenItIs(item),
            tag: `neo-reminder-${item.delivery_id}`,
          });
        }
      } catch {
        // Transient failures (offline, backend restarting) just skip a beat.
      }
      window.clearTimeout(timer);
      if (!gone) timer = window.setTimeout(poll, wait);
    }
    poll();
    window.addEventListener(REMINDER_EVENT, poll);
    return () => {
      gone = true;
      window.clearTimeout(timer);
      window.removeEventListener(REMINDER_EVENT, poll);
      quiet();
    };
  }, [quiet]);

  async function dismiss(deliveryId) {
    const left = reminders.filter((item) => item.delivery_id !== deliveryId);
    if (ringing.current && !ringsOn(ringing.current.ids, left)) quiet();
    setReminders((current) => current.filter((item) => item.delivery_id !== deliveryId));
    try {
      await api.ackCalendarReminder(deliveryId);
    } catch {
      // If the ack fails the next poll will just show it again.
    }
  }

  if (!reminders.length) return null;

  return (
    <div className="reminder-toast-stack" role="status" aria-live="polite">
      {reminders.map((item) => (
        <div key={item.delivery_id} className="reminder-toast">
          <div className="reminder-toast-body">
            <strong>{item.event_title}</strong>
            <span>{whenItIs(item)}</span>
          </div>
          {item.insists ? (
            <button className="neo-button" type="button" onClick={() => dismiss(item.delivery_id)}>Stop</button>
          ) : (
            <button
              className="reminder-toast-dismiss"
              type="button"
              onClick={() => dismiss(item.delivery_id)}
              aria-label="Dismiss reminder"
            >
              ×
            </button>
          )}
        </div>
      ))}
    </div>
  );
}
