import { useSyncExternalStore } from "react";

import { localAi, progressOf, timeLeft } from "./localAi.js";
import "./localAi.css";

/** The setup's progress in the sidebar, while the person is somewhere else in Neo. */
export default function LocalAiCard({ onOpen }) {
  const { status, finishing, outcome } = useSyncExternalStore(localAi.subscribe, localAi.get, localAi.get);
  const progress = progressOf(status);
  const name = status?.model?.name || outcome?.name || "Neo's AI";
  let title = `Setting up, ${progress.percent}%`;
  let detail = timeLeft(progress.secondsLeft) || name;
  if (outcome?.result === "ready") [title, detail] = ["Neo is ready", `${name} answered a test message.`];
  else if (outcome?.result === "kept") [title, detail] = [`${name} is ready`, `Neo still uses ${outcome.kept}.`];
  else if (outcome?.result === "failed") [title, detail] = ["Setup needs attention", `${name} did not start.`];
  else if (finishing || progress.state === "finish") [title, detail] = ["Almost ready", `Trying ${name} for the first time.`];
  else if (progress.state === "waiting") detail = "Interrupted. Neo will try again by itself.";
  else if (progress.state === "stopped") {
    [title, detail] = progress.item?.reason === "user"
      ? [`Setup paused at ${progress.percent}%`, name]
      : ["Setup needs attention", `Stopped at ${progress.percent}%.`];
  }
  const bar = !outcome && progress.total > 0;
  return (
    <button type="button" className="la-card" onClick={onOpen}>
      <span className="la-card-title">{title}</span>
      <span className="la-card-detail">{detail}</span>
      {bar ? (
        <span className="la-bar" aria-hidden="true"><span style={{ width: `${progress.percent}%` }} /></span>
      ) : null}
    </button>
  );
}
