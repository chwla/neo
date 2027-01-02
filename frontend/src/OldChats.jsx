import { useRef, useState } from "react";

import { api } from "./api.js";

const chats = (count) => `${count.toLocaleString()} ${count === 1 ? "chat" : "chats"}`;

/** What came of it, in words. */
export function outcome({ brought, here_already: already, empty, unreadable, sources = [] }) {
  const parts = [];
  if (brought) {
    parts.push(`${chats(brought)} brought in. The newest are in the sidebar under ${
      sources.map((source) => `\u201cFrom ${source}\u201d`).join(" and ")}, and Search chats finds all of them.`);
  } else if (already) parts.push("Nothing new in this file.");
  else parts.push("There was no chat with any words in this file.");
  if (already) parts.push(`${chats(already)} ${already === 1 ? "was" : "were"} here already.`);
  if (brought && empty) parts.push(`${chats(empty)} had nothing in ${empty === 1 ? "it" : "them"}.`);
  if (unreadable) parts.push(`${chats(unreadable)} could not be read.`);
  return parts.join(" ");
}

/** Chats from ChatGPT and Claude, out of the file each of them gives a person who asks. */
export default function OldChats({ onChatsChanged }) {
  const picker = useRef(null);
  const [busy, setBusy] = useState(false);
  const [said, setSaid] = useState("");
  const [error, setError] = useState("");

  async function take(file) {
    setBusy(true);
    setError("");
    setSaid("Looking through the file");
    try {
      let last = null;
      await api.bringInChats(file, (event) => {
        if (event.type === "error") throw new Error(event.detail);
        last = event;
        if (event.type === "progress") setSaid(`${chats(event.brought)} so far`);
      });
      setSaid(last?.type === "done" ? outcome(last) : "Neo was closed before it was finished. Choose the file again to go on.");
    } catch (caught) {
      setSaid("");
      setError(caught.message || String(caught));
    }
    setBusy(false);
    onChatsChanged?.();
  }

  return (
    <div className="stg-row old-chats">
      <div className="stg-row-text">
        <strong>Bring in your chats from ChatGPT or Claude</strong>
        <p>
          The file is read on this computer and sent nowhere. The chats land in a folder of their own, and
          nothing from them goes into memory by itself.
        </p>
        {said ? <p className="old-chats-said" role="status">{said}</p> : null}
        {error ? <p className="stg-problem" role="alert">{error}</p> : null}
        <details>
          <summary>How to get the file</summary>
          <p><strong>ChatGPT:</strong> Settings, Data controls, Export data. A link comes by email, often within a day.</p>
          <p><strong>Claude:</strong> Settings, Privacy, Export data. A link comes by email.</p>
          <p>Download the .zip and choose it here as it is. Choosing it twice does no harm.</p>
        </details>
      </div>
      <div className="stg-row-control">
        <input ref={picker} type="file" accept=".zip,.json,application/zip,application/json" hidden
          onChange={(event) => { const [file] = event.target.files; event.target.value = ""; if (file) take(file); }} />
        <button type="button" className="neo-button" disabled={busy} onClick={() => picker.current?.click()}>
          {busy ? "Bringing them in" : "Choose the file"}
        </button>
      </div>
    </div>
  );
}
