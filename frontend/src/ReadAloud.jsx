import { useState } from "react";

import { renderMessageHtml } from "./chatPresentation.js";
import { canReadAloud, readAloud, stopReading, useReading } from "./readAloud.js";

/** Reads one answer aloud and stops again. Says why when this computer cannot. */
export default function ReadAloud({ id, content }) {
  const reading = useReading() === id;
  const [why, setWhy] = useState("");
  if (!canReadAloud() || !content?.trim()) return null;
  return (
    <>
      <button type="button" className={`message-copy${reading ? " is-on" : ""}`}
        onClick={async () => (reading ? stopReading() : setWhy(await readAloud(id, renderMessageHtml(content))))}
        aria-label={reading ? "Stop reading" : "Read aloud"} title={reading ? "Stop reading" : "Read aloud"} aria-pressed={reading}>
        <svg className="system-nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.75" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
          {reading ? <rect x="7" y="7" width="10" height="10" rx="1.5" /> : (
            <><path d="M4 10v4h3.5L12 18V6L7.5 10H4z" /><path d="M15.5 9.5a3.6 3.6 0 0 1 0 5" /><path d="M18 7a7 7 0 0 1 0 10" /></>
          )}
        </svg>
      </button>
      {why ? <span className="message-why" role="status">{why}</span> : null}
    </>
  );
}
