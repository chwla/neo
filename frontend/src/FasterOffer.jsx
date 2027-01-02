import { useEffect, useState } from "react";

import { api } from "./api.js";
import { modelTitle } from "./chatPresentation.js";

const KEPT_KEY = "neo-slow-kept";
/** People read about this many tokens a second; slower than that, they wait for the words. */
const READING_PACE = 5.3;
/** And a short answer is over before it is worth talking about. */
const LONG_MS = 40_000;

function kept() {
  try { return JSON.parse(localStorage.getItem(KEPT_KEY) || "[]"); } catch { return []; }
}

/** Whether the last two answers of `model` in a chat were both written slower than one reads. */
export function writesSlowly(messages, model) {
  const answers = messages.filter((message) => message.role === "assistant" && !message.agent && message.model_name === model);
  const last = answers.slice(-2);
  return last.length === 2 && last.at(-1) === messages.at(-1) && last.every((message) => {
    const { total_ms: total, generation_ms: writing } = message.metadata?.timings || {};
    return total >= LONG_MS && writing > 0 && message.completion_tokens > 0
      && message.completion_tokens / (writing / 1000) < READING_PACE;
  });
}

/** Offered once per AI, under an answer that came slowly. Nothing is changed or fetched by itself. */
export default function FasterOffer({ messages, llm, llms, onUse, onLook }) {
  const [answered, setAnswered] = useState(kept);
  const slow = Boolean(llm) && llm.on_this_computer !== false && !answered.includes(llm.model) && writesSlowly(messages, llm.model);
  const [faster, setFaster] = useState(undefined);
  useEffect(() => {
    if (!slow) return undefined;
    let over = false;
    setFaster(undefined);
    api.fasterLlm().then(({ id }) => { if (!over) setFaster(llms.find((one) => one.id === id) || null); }).catch(() => { /* no offer */ });
    return () => { over = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- looked up when it becomes slow, not at every change of the list
  }, [slow, llm?.id]);
  if (!slow || faster === undefined) return null;
  const done = () => {
    const all = [...answered, llm.model];
    setAnswered(all);
    try { localStorage.setItem(KEPT_KEY, JSON.stringify(all.slice(-50))); } catch { /* offered again another time */ }
  };
  const name = faster && modelTitle(faster.title || faster.model);
  return (
    <p className="tell-me" role="status">
      <span>
        {faster
          ? `This AI writes slowly on this computer. ${name} is smaller: it usually answers faster, but knows less.`
          : "This AI writes slowly on this computer. A smaller one usually answers faster, but knows less."}
      </span>
      <span className="tell-me-acts">
        <button type="button" className="ahead-word is-main" onClick={() => { done(); if (faster) onUse(faster.id); else onLook(); }}>
          {faster ? `Use ${name}` : "See smaller ones"}
        </button>
        <button type="button" className="ahead-word" onClick={done}>Keep this one</button>
      </span>
    </p>
  );
}
