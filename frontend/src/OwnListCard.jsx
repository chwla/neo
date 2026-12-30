import { useEffect, useState } from "react";

import { api } from "./api.js";

const SHOWN = 700;
const TAKE_BACK = {
  task: (id, before) => (before ? api.setTaskStatus(id, before) : api.deleteTask(id)),
  note: (id) => api.deleteNote(id),
  project: (id) => api.deleteWorkspaceProject(id),
};

/** What a note says, read when it is shown: the chat itself only keeps which note it was. */
function FoundNote({ id, onOpen }) {
  const [note, setNote] = useState(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const reading = new AbortController();
    api.note(id, { signal: reading.signal })
      .then((found) => setNote(found.note))
      .catch(() => { if (!reading.signal.aborted) setFailed(true); });
    return () => reading.abort();
  }, [id]);
  if (failed) return <p className="own-note-gone">This note is not there any more.</p>;
  if (!note) return null;
  const locked = note.content_format === "encrypted";
  const text = locked ? "This note is locked. Open it to unlock it." : note.body;
  return (
    <div className="own-note" role="group" aria-label={note.title}>
      <div className="own-note-text">{text.length > SHOWN ? `${text.slice(0, SHOWN).trimEnd()}…` : text}</div>
      <button className="neo-button secondary" type="button" onClick={() => onOpen("note", id)}>Open note</button>
    </div>
  );
}

/** Under a reply about the person's own tasks, notes or projects: open it, or take it back. */
export default function OwnListCard({ about, onOpen }) {
  const { did, what, ids = [], before = {} } = about;
  const [state, setState] = useState("done");
  if (!ids.length || !TAKE_BACK[what]) return null;
  if (did === "found") {
    return <div className="own-list">{ids.map((id) => <FoundNote id={id} key={id} onOpen={onOpen} />)}</div>;
  }

  async function takeBack() {
    setState("busy");
    const results = await Promise.allSettled(ids.map((id) => TAKE_BACK[what](id, before[id])));
    const failed = results.filter((one) => one.status === "rejected" && one.reason?.status !== 404);
    setState(failed.length ? "failed" : "undone");
  }

  if (state === "undone") {
    return <p className="own-list-said" role="status">{did === "finished" ? "Not ticked off any more." : "Taken back."}</p>;
  }
  return (
    <div className="own-list row">
      <button className="neo-button secondary" type="button" onClick={() => onOpen(what, ids.length === 1 ? ids[0] : null)}>
        {ids.length === 1 ? `Open ${what}` : "Open tasks"}
      </button>
      <button className="neo-button secondary" type="button" disabled={state === "busy"} onClick={takeBack}>Undo</button>
      {state === "failed" ? <span className="own-list-said error" role="alert">That did not work. Try again.</span> : null}
    </div>
  );
}
