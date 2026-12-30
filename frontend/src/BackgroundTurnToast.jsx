import { useEffect, useRef } from "react";

import { playChime, soundWanted } from "./chime.js";
import { showSystemNotification } from "./systemNotification.js";

export const NOTIFY_STORAGE_KEY = "neo-notify-background-chats";

const OUTCOMES = {
  "run.completed": "Finished replying",
  "run.failed": "Stopped with an error",
  "run.cancelled": "Stopped",
  "run.interrupted": "Interrupted when Neo stopped",
  "workflow.waiting": "Waiting for your OK",
  "workflow.done": "Workflow finished",
  "approval.required": "Needs your yes",
  "research.done": "Research finished",
  "research.failed": "Research stopped with an error",
};

//: What waits for an answer. It stays on the screen until it is opened or put away.
const ASKS = new Set(["approval.required", "workflow.waiting"]);
//: An approval that is only heard of now, because a page was opened again, is no news.
const FRESH_MS = 30_000;

export function isFresh(event, now = Date.now()) {
  const at = Date.parse(event?.created_at || "");
  return !Number.isFinite(at) || now - at < FRESH_MS;
}

const nameOf = (notice, chatTitles) => notice.title || chatTitles.get(notice.chatId) || "";

/**
 * Whether a finished turn is worth interrupting someone about.
 *
 * Pure, and exported, because the rule is the whole feature and it is easier to
 * be sure of in a test than in a browser: tell them about a chat they are not
 * looking at, and never about the one they are watching finish.
 *
 * `visibleChatId` is already null whenever another view (Tasks, Files, Notes) is
 * on screen, so a turn finishing while the user is somewhere else in the app
 * counts as unseen without this having to know which view is up.
 */
export function shouldNotify({ chatId, visibleChatId, hidden }) {
  if (!chatId) return false;
  return hidden || chatId !== visibleChatId;
}

export function notificationsEnabled(storage = globalThis.localStorage) {
  try {
    return storage?.getItem(NOTIFY_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

/**
 * Tells the user a background chat is done.
 *
 * Push-driven rather than polled: `ReminderToast` polls because calendar
 * reminders have no live transport, but a finished turn arrives on the chat
 * stream the moment it happens. The two share their styles so the stacks look
 * like one thing.
 */
export default function BackgroundTurnToast({ notices, chatTitles, onOpen, onDismiss }) {
  const announced = useRef(new Set());

  useEffect(() => {
    const news = notices.filter((notice) => !announced.current.has(notice.id));
    if (!news.length) return;
    for (const notice of news) announced.current.add(notice.id);
    const heard = news.filter((notice) => notice.outcome !== "run.cancelled");
    if (heard.length && soundWanted()) playChime(heard.some((notice) => ASKS.has(notice.outcome)));
    if (!notificationsEnabled()) return;
    for (const notice of news) {
      showSystemNotification(nameOf(notice, chatTitles) || "Neo", {
        body: OUTCOMES[notice.outcome] || "Finished",
        // Coalesced per chat, so a talkative conversation replaces its own
        // notification instead of stacking five of them.
        tag: `neo-chat-${notice.chatId}`,
      }).then((shown) => {
        // A worker's notification (iOS) brings Neo forward on its own when clicked.
        if (shown?.kind !== "page") return;
        shown.notification.onclick = () => {
          window.focus();
          onOpen(notice.chatId, notice.outcome);
          shown.notification.close();
        };
      });
    }
  }, [notices, chatTitles, onOpen]);

  useEffect(() => {
    if (!notices.length) return undefined;
    const timers = notices.filter((notice) => !ASKS.has(notice.outcome)).map((notice) =>
      window.setTimeout(() => onDismiss(notice.id), 8000),
    );
    return () => timers.forEach((timer) => window.clearTimeout(timer));
  }, [notices, onDismiss]);

  if (!notices.length) return null;

  return (
    <div className="reminder-toast-stack" role="status" aria-live="polite">
      {notices.map((notice) => (
        <div
          key={notice.id}
          className={`reminder-toast${/\.failed$/.test(notice.outcome) ? " is-failed" : ""}`}
        >
          <button
            className="reminder-toast-body reminder-toast-open"
            type="button"
            onClick={() => {
              onOpen(notice.chatId, notice.outcome);
              onDismiss(notice.id);
            }}
          >
            <strong>{nameOf(notice, chatTitles) || "Chat"}</strong>
            <span>{OUTCOMES[notice.outcome] || "Finished"}</span>
          </button>
          <button
            className="reminder-toast-dismiss"
            type="button"
            onClick={() => onDismiss(notice.id)}
            aria-label="Dismiss"
          >
            ×
          </button>
        </div>
      ))}
    </div>
  );
}
