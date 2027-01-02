import { useEffect, useRef, useState } from "react";

import { formatMessageTime } from "./chatPresentation.js";

const HELD = {
  stopped: "You stopped Neo, so nothing goes out by itself.",
  failed: "The last answer failed, so nothing goes out by itself.",
  interrupted: "Neo was closed in between, so nothing goes out by itself.",
};

const PATHS = {
  first: ["M6 5h12", "M12 19V9.5", "M7.5 14 12 9.5l4.5 4.5"],
  edit: ["M5 19l1-4L16 5l3 3L9 18l-4 1z"],
  remove: ["M7 7l10 10", "M17 7 7 17"],
};

function Act({ kind, label, onClick, disabled }) {
  return (
    <button type="button" className={`ahead-act is-${kind}`} aria-label={label} title={label}
      onClick={onClick} disabled={disabled}>
      <svg viewBox="0 0 24 24" aria-hidden="true">
        {PATHS[kind].map((path) => <path key={path} d={path} />)}
      </svg>
    </button>
  );
}

/** A moment ahead, in epoch seconds: "7:31 PM" today, with the day later on. */
function when(at, before = "") {
  const said = formatMessageTime(new Date(at * 1000).toISOString());
  return said.includes(",") ? said : `${before}${said}`;
}

function Editing({ prompt, onSave, onCancel }) {
  const [text, setText] = useState(prompt);
  const field = useRef(null);
  useEffect(() => {
    const box = field.current;
    box.focus();
    box.setSelectionRange(box.value.length, box.value.length);
  }, []);
  return (
    <div className="ahead-editing">
      <textarea
        ref={field}
        rows={Math.min(5, prompt.split("\n").length + Math.floor(prompt.length / 80))}
        aria-label="Change this message"
        value={text}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            event.stopPropagation();
            onCancel();
          } else if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent?.isComposing) {
            event.preventDefault();
            if (text.trim()) onSave(text.trim());
          }
        }}
      />
      <button type="button" className="ahead-word" onClick={onCancel}>Cancel</button>
      <button type="button" className="ahead-word is-main" disabled={!text.trim()}
        onClick={() => onSave(text.trim())}>Save</button>
    </div>
  );
}

/**
 * What the person has already written while Neo is still busy, above the box it was written in.
 *
 * The list belongs to the server (`/chats/{id}/waiting`), so it is the same after a reload and
 * in every window, and the next one goes out whether or not any window is open.
 */
export default function WaitingMessages({
  messages, held, usedUp, working, nowMeans, onChange, onRemove, onNow, onFirst, onGo, onCarryOn,
}) {
  const [editing, setEditing] = useState(null);
  if (!messages.length && !usedUp) return null;
  // One that waits for its own time keeps nobody else waiting.
  const next = messages.filter((message) => !message.after);
  return (
    <section className="ahead" aria-label="Messages waiting to be sent">
      {usedUp ? (
        <div className="ahead-top is-used-up" role="status">
          <span>{usedUp.name} is used up until {when(usedUp.at)}.</span>
          <span className="ahead-acts">
            <button type="button" className="ahead-word is-main" onClick={() => onCarryOn(false)}>Carry on then</button>
            {usedUp.another ? (
              <button type="button" className="ahead-word" onClick={() => onCarryOn(true)}>Go on now with another plan</button>
            ) : null}
          </span>
        </div>
      ) : null}
      {next.length || (messages.length && held) ? <div className="ahead-top">
        <span role="status">
          {held
            ? HELD[held] || HELD.stopped
            : next.length > 1 ? `${next.length} messages go out one after the other` : "Goes out when Neo is done"}
        </span>
        {held ? (
          <button type="button" className="ahead-word is-main" onClick={onGo}>
            {messages.length > 1 ? "Send them" : "Send it"}
          </button>
        ) : null}
      </div> : null}
      <ol className="ahead-lines">
        {messages.map((message, index) => (
          <li key={message.id} className="ahead-line">
            {editing === message.id ? (
              <Editing
                prompt={message.prompt}
                onCancel={() => setEditing(null)}
                onSave={(text) => {
                  setEditing(null);
                  if (text !== message.prompt || message.problem) onChange(message.id, text);
                }}
              />
            ) : (
              <>
                <span className="ahead-words" title={message.prompt}>{message.prompt}</span>
                {message.file_ids?.length ? (
                  <span className="ahead-note">
                    {message.file_ids.length > 1 ? `${message.file_ids.length} files` : "1 file"}
                  </span>
                ) : null}
                {message.image_ids?.length ? (
                  <span className="ahead-note">
                    {message.image_ids.length > 1 ? `${message.image_ids.length} pictures` : "1 picture"}
                  </span>
                ) : null}
                {message.next_step ? (
                  <span className="ahead-note">Neo reads this at its next step</span>
                ) : null}
                {message.after ? <span className="ahead-note">Goes out {when(message.after, "at ")}</span> : null}
                <span className="ahead-acts">
                  {(working || message.after || message.problem) && !message.next_step ? (
                    <button type="button" className="ahead-word" title={working ? nowMeans : undefined}
                      disabled={message.sending} onClick={() => onNow(message.id)}>Send now</button>
                  ) : null}
                  {index > 0 && !message.next_step && !message.after ? (
                    <Act kind="first" label="Put first" disabled={message.sending}
                      onClick={() => onFirst(message.id)} />
                  ) : null}
                  {message.next_step ? null : (
                    <Act kind="edit" label="Change" disabled={message.sending}
                      onClick={() => setEditing(message.id)} />
                  )}
                  <Act kind="remove" label="Remove" disabled={message.sending}
                    onClick={() => onRemove(message.id)} />
                </span>
              </>
            )}
            {message.problem ? (
              <span className="ahead-problem" role="alert">{message.problem}</span>
            ) : null}
          </li>
        ))}
      </ol>
    </section>
  );
}
