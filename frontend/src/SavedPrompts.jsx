import { useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { Modal } from "./App.jsx";

function Editor({ prompt, onSaved, onCancel }) {
  const [name, setName] = useState(prompt.name || "");
  const [text, setText] = useState(prompt.text || "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const nameRef = useRef(null);
  useEffect(() => { nameRef.current?.focus(); }, []);

  async function save(event) {
    event.preventDefault();
    setBusy(true);
    try {
      await onSaved(prompt.id ? await api.changePrompt(prompt.id, { name, text }) : await api.keepPrompt({ name, text }));
    } catch (caught) {
      setError(caught.message || String(caught));
      setBusy(false);
    }
  }

  return (
    <form className="prompt-editor" onSubmit={save}>
      <label className="neo-field">
        <span className="neo-field-label">Name</span>
        <input ref={nameRef} value={name} maxLength={80} onChange={(event) => setName(event.target.value)}
          placeholder="Without one, its first words are used" />
      </label>
      <label className="neo-field">
        <span className="neo-field-label">Prompt</span>
        <textarea value={text} rows={7} maxLength={20000} onChange={(event) => setText(event.target.value)} />
        <small className="neo-field-hint">
          Put what changes each time in [brackets]. It is marked for you when you use the prompt.
        </small>
      </label>
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
      <div className="prompt-acts">
        <button type="button" className="neo-button" onClick={onCancel}>Cancel</button>
        <button type="submit" className="neo-button primary" disabled={busy || !text.trim()}>Save</button>
      </div>
    </form>
  );
}

/**
 * All saved prompts: use one, write one, change or delete it.
 *
 * `draft` is a text to save right away, from a message that was sent.
 */
export default function SavedPrompts({ prompts, draft = "", onChanged, onUse, onClose }) {
  const [editing, setEditing] = useState(draft ? { text: draft } : null);
  const [going, setGoing] = useState("");
  const [error, setError] = useState("");

  async function remove(id) {
    try {
      await api.forgetPrompt(id);
      setGoing("");
      await onChanged();
    } catch (caught) {
      setError(caught.message || String(caught));
    }
  }

  return (
    <Modal title={editing ? (editing.id ? "Change this prompt" : "Save a prompt") : "Saved prompts"}
      onClose={onClose} className="prompt-dialog"
      backLabel={editing && !draft ? "Saved prompts" : ""} onBack={() => setEditing(null)}>
      {editing ? (
        <Editor key={editing.id || "new"} prompt={editing} onCancel={() => (draft ? onClose() : setEditing(null))}
          onSaved={async () => { await onChanged(); if (draft) onClose(); else setEditing(null); }} />
      ) : (
        <>
          {prompts.length ? (
            <ul className="prompt-list">
              {prompts.map((one) => (
                <li key={one.id}>
                  <button type="button" className="prompt-use" onClick={() => onUse(one)} title="Put it in the message box">
                    <strong>{one.name}</strong>
                    <span>{one.text}</span>
                  </button>
                  {going === one.id ? (
                    <span className="prompt-acts">
                      <button type="button" className="ahead-word" onClick={() => setGoing("")}>Keep</button>
                      <button type="button" className="ahead-word is-main" onClick={() => remove(one.id)}>Yes, delete</button>
                    </span>
                  ) : (
                    <span className="prompt-acts">
                      <button type="button" className="ahead-word" onClick={() => setEditing(one)}>Change</button>
                      <button type="button" className="ahead-word" onClick={() => setGoing(one.id)}>Delete</button>
                    </span>
                  )}
                </li>
              ))}
            </ul>
          ) : <p className="prompt-none">Save what you ask often. Type / in an empty message to bring it up.</p>}
          {error ? <p className="neo-error" role="alert">{error}</p> : null}
          <div className="prompt-acts">
            {prompts.length ? <small>Type / in an empty message to find one.</small> : null}
            <button type="button" className="neo-button primary" onClick={() => setEditing({})}>New prompt</button>
          </div>
        </>
      )}
    </Modal>
  );
}
