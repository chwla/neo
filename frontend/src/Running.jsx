import { useEffect, useState } from "react";

import { api } from "./api.js";
import { Modal } from "./App.jsx";
import { about, KIND } from "./running.js";

const STOPS = {
  answer: (item) => api.cancelChatGeneration(item.chat_id, item.id),
  task: (item) => api.cancelAgentSession(item.id),
  research: (item) => api.researchCancel(item.id),
  workflow: (item) => api.workflowStop(item.id),
  later: (item) => api.removeWaiting(item.chat_id, item.id),
};

function Row({ item, onOpen, onStop }) {
  return (
    <li>
      <button type="button" className={`prompt-use${item.state === "asks" ? " is-asking" : ""}`} onClick={() => onOpen(item)}>
        <strong>{item.title || KIND[item.kind]}</strong>
        <span>{about(item)}</span>
      </button>
      {onStop ? (
        <button type="button" className="neo-button" onClick={() => onStop(item)}
          aria-label={`${item.state === "later" ? "Cancel" : "Stop"}: ${item.title}`}>
          {item.state === "later" ? "Cancel" : "Stop"}
        </button>
      ) : null}
    </li>
  );
}

/** Everything that goes on, with what needs the person first, and what is done since yesterday. */
export default function Running({ list, onLook, onOpen, onClose }) {
  const [error, setError] = useState("");
  useEffect(() => { onLook(); }, [onLook]);
  async function stop(item) {
    setError("");
    try {
      await STOPS[item.kind](item);
    } catch (caught) {
      setError(caught.message || String(caught));
    }
    onLook();
  }
  return (
    <Modal title="What is running" onClose={onClose}>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
      {list.going.length ? (
        <ul className="prompt-list">
          {list.going.map((item) => <Row key={item.id} item={item} onOpen={onOpen} onStop={stop} />)}
        </ul>
      ) : <p className="prompt-none">Nothing is running.</p>}
      {list.done.length ? (
        <>
          <h3 className="running-done">Done since yesterday</h3>
          <ul className="prompt-list">
            {list.done.map((item) => <Row key={item.id} item={item} onOpen={onOpen} />)}
          </ul>
        </>
      ) : null}
    </Modal>
  );
}
