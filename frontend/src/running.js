import { useCallback, useEffect, useRef, useState } from "react";

import { api, STARTED } from "./api.js";
import { formatMessageTime } from "./chatPresentation.js";

/** While something goes on that no open chat reports, look again this often. */
const LOOK_AGAIN_MS = 10_000;

export const KIND = { answer: "Answer", task: "Task", research: "Research", workflow: "Workflow", later: "Carries on" };

/** The page that shows this kind of work itself. */
const VIEW = { research: "research", workflow: "workflows" };

/** The line in the sidebar: how much goes on that is not on the screen anyway. */
export function summary(going, { chatId = null, view = "" } = {}) {
  const elsewhere = going.filter((item) => (item.chat_id === null || item.chat_id !== chatId) && VIEW[item.kind] !== view);
  const asks = elsewhere.filter((item) => item.state === "asks").length;
  const works = elsewhere.filter((item) => item.state === "working" || item.state === "queued").length;
  const later = elsewhere.length - asks - works;
  return {
    asks: asks ? `${asks} ${asks === 1 ? "needs" : "need"} you` : "",
    works: works ? `${works} at work` : later && !asks ? `${later} for later` : "",
  };
}

/** What a row says under its name. */
export function about(item) {
  const kind = KIND[item.kind];
  if (item.state === "later") return `Carries on ${formatMessageTime(item.at)}`;
  if (item.state === "done" || item.state === "failed") {
    return `${kind}, ${item.state === "failed" ? "stopped with an error" : "done"} ${formatMessageTime(item.at)}`;
  }
  const what = item.kind === "research" && item.percent ? `${item.percent}%` : item.kind === "research" ? "" : item.detail;
  const state = { asks: item.kind === "workflow" ? "waits for your OK" : "needs your yes", queued: "waits for its turn", working: "" }[item.state];
  return [kind, what, state].filter(Boolean).join(", ");
}

/** The list, kept fresh: `changed` is anything that moves when a chat starts or ends. */
export function useRunning(changed, on = true) {
  const [list, setList] = useState({ going: [], done: [] });
  const asked = useRef(0);
  const look = useCallback(async () => {
    if (!on) return;
    const mine = ++asked.current;
    const found = await api.running().catch(() => null);
    if (found && mine === asked.current) setList(found);
  }, [on]);
  useEffect(() => {
    const timer = setTimeout(look, 250);  // several things move together
    return () => clearTimeout(timer);
  }, [changed, look]);
  useEffect(() => {
    window.addEventListener(STARTED, look);
    return () => window.removeEventListener(STARTED, look);
  }, [look]);
  const goesOn = list.going.length > 0;
  useEffect(() => {
    if (!goesOn) return undefined;
    const again = () => { if (!document.hidden) look(); };
    const timer = setInterval(again, LOOK_AGAIN_MS);
    document.addEventListener("visibilitychange", again);
    return () => { clearInterval(timer); document.removeEventListener("visibilitychange", again); };
  }, [goesOn, look]);
  return [list, look];
}
