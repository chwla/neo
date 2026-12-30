import { useEffect, useState, useSyncExternalStore } from "react";

import { api } from "./api.js";
import { OPEN_MEMORY, memoryQuestions, memoryUse } from "./memoryStatus.js";

const questions = memoryQuestions(() => api.memoryChoices());

const fitting = (kept) => (kept === 1 ? "the memory that fits" : `the ${kept} memories that fit`);
const stay = "Your memories stay on this computer.";
// Keys are the names of the choices on the Memory page (``MemoryChoices``).
const ASKS = {
  share_online: {
    why: (kept) => `This AI is online, so it did not get ${fitting(kept)}. May online AIs read what fits your message?`,
    yes: "Yes, they may", no: "No, keep them here",
    then: "From your next message on, online AIs get the memories that fit.", stay,
  },
  share_coding_apps: {
    why: (kept) => `A coding app did this, so it did not get ${fitting(kept)}. May coding apps read what fits a task?`,
    yes: "Yes, they may", no: "No, keep them here",
    then: "From your next task on, coding apps get the memories that fit.", stay,
  },
  read_with_plan: {
    why: () => "No AI on this computer can look for things to remember in what you told this app. May Neo ask the app itself? Each time uses a little of your plan.",
    yes: "Yes, use my plan", no: "No, thanks",
    then: "From your next task on, Neo asks the app what to remember.", stay: "Neo will not use your plan for this.",
  },
};

export const decidedAboutMemory = (choices) => questions.now(choices);

// Asked where it matters and only once: something in memory fitted, and the AI may not read it.
export function MemoryQuestion({ message }) {
  const { ask, kept } = memoryUse(message);
  const [answer, setAnswer] = useState(null);
  const [failed, setFailed] = useState(false);
  const its = ASKS[ask];
  const { id } = message;
  useEffect(() => (its ? questions.add(id, ask) : undefined), [ask, id, its]);
  const asked = useSyncExternalStore(questions.subscribe, () => questions.asks(id), () => false);
  if (!its || (!asked && answer === null)) return null;

  const decide = async (yes) => {
    setFailed(false);
    try {
      const choices = await api.chooseMemory({ [ask]: yes });
      setAnswer(yes);
      questions.now(choices);
    } catch {
      setFailed(true);
    }
  };

  if (answer !== null) {
    return (
      <p className="memory-ask" role="status">
        {answer ? its.then : its.stay} You can change this in Memory.
      </p>
    );
  }
  return (
    <div className="memory-ask" role="group" aria-label="Memory">
      <p>{its.why(kept)}</p>
      <div className="memory-ask-answers">
        <button type="button" className="neo-button" onClick={() => decide(true)}>{its.yes}</button>
        <button type="button" className="neo-button" onClick={() => decide(false)}>{its.no}</button>
        {kept > 0 && <button type="button" className="memory-ask-look" onClick={() => window.dispatchEvent(new Event(OPEN_MEMORY))}>Look at my memories</button>}
      </div>
      {failed ? <p role="alert">That was not saved. Try again.</p> : null}
    </div>
  );
}

// "With 2 memories": opens exactly those, to look at, change or forget.
export function MemoryUsed({ message }) {
  const { used } = memoryUse(message);
  if (used.length === 0) return null;
  const open = () => window.dispatchEvent(new CustomEvent(OPEN_MEMORY, { detail: { ids: used } }));
  return (
    <span className="message-memory">
      <button type="button" title="See what Neo knew for this answer" onClick={open}>
        With {used.length === 1 ? "1 memory" : `${used.length} memories`}
      </button>
    </span>
  );
}
