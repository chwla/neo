import { useEffect, useState, useSyncExternalStore } from "react";

import { api } from "./api.js";
import { parseNeoTimestamp } from "./chatPresentation.js";
import { waiting as asked } from "./MemoryAsk.jsx";
import { OPEN_MEMORY, memoryNote, waitsForMemory, watchMemory } from "./memoryStatus.js";

// What became of memory after a reply, in its footer. Neo looks for memories once the reply
// is done, so the note only appears when the server says the save has happened.
export function MemoryNote({ message }) {
  const [fresh] = useState(() => Date.now() - parseNeoTimestamp(message.created_at) < 300_000);
  const [found, setFound] = useState(null);
  const stored = message.metadata?.memory_extraction;
  const waiting = fresh && waitsForMemory(stored);

  useEffect(() => {
    if (!waiting) return undefined;
    return watchMemory(() => api.getMessageMemory(message.chat_id, message.id), setFound);
  }, [waiting, message.chat_id, message.id]);

  const state = found ?? stored;
  const asks = state?.asks?.join(" ") ?? "";
  useEffect(() => (asks ? asked.add(message.id, asks.split(" ")) : undefined), [asks, message.id]);
  const elsewhere = useSyncExternalStore(asked.subscribe, () => asked.elsewhere(message.id), () => false);

  // What this answer asks about stands under it (``MemoryAsk``), until it is decided.
  const text = state?.notice === "asks" && asks && !elsewhere ? "" : memoryNote(state, fresh);
  if (!text) return null;
  return (
    <span className="message-memory" role="status">
      <button type="button" title="Open Memory" onClick={() => window.dispatchEvent(new Event(OPEN_MEMORY))}>{text}</button>
    </span>
  );
}
