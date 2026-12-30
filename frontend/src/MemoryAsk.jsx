import { useEffect, useRef, useState, useSyncExternalStore } from "react";

import { api } from "./api.js";
import { worded } from "./memoryList.js";
import { memoriesWaiting } from "./memoryStatus.js";

export const waiting = memoriesWaiting(() => api.memoryCandidates());

// "May Neo remember this?", right under the answer it is about.
export function MemoryAsk({ message }) {
  const entries = useSyncExternalStore(waiting.subscribe, () => waiting.of(message.id), () => waiting.of(null));
  const [said, setSaid] = useState("");
  const [busy, setBusy] = useState(false);
  const status = useRef(null);
  useEffect(() => {
    if (said) status.current?.focus({ preventScroll: true }); // the button that was pressed is gone
  }, [said]);
  if (!entries.length && !said) return null;

  const decide = async (entry, yes) => {
    setBusy(true);
    setSaid("");
    try {
      const done = await (yes ? api.acceptMemoryCandidate : api.rejectMemoryCandidate)(entry.id, { expected_revision: entry.revision });
      waiting.settled(entry.id);
      // In another tab they may have said yes before this no.
      setSaid(yes || done?.state === "applied" ? "Neo remembers it. You can change it in Memory." : "Neo leaves it out.");
    } catch {
      setSaid("That did not work. Try again, or decide in Memory.");
      waiting.again();
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="memory-ask" role="group" aria-label="Memory">
      {entries.length > 0 && <p>May Neo remember this?</p>}
      {entries.map((entry) => (
        <div key={entry.id} className="memory-ask-one">
          <p>{worded(entry)}</p>
          <button type="button" className="neo-button" disabled={busy} aria-label={`Yes, remember: ${worded(entry)}`} onClick={() => decide(entry, true)}>Yes</button>
          <button type="button" className="neo-button" disabled={busy} aria-label={`No, leave out: ${worded(entry)}`} onClick={() => decide(entry, false)}>No</button>
        </div>
      ))}
      {said && <p ref={status} role="status" tabIndex={-1}>{said}</p>}
    </div>
  );
}
