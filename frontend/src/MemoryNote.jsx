import { useEffect, useState } from "react";

import { api } from "./api.js";
import { parseNeoTimestamp } from "./chatPresentation.js";
import { memoryNote, waitsForMemory, watchMemory } from "./memoryStatus.js";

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

  const text = memoryNote(found ?? stored, fresh);
  return text ? <span className="message-memory" role="status">{text}</span> : null;
}
