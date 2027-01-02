import { useEffect, useLayoutEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { Modal } from "./App.jsx";
import DiffView from "./DiffView.jsx";

const verbs = { changed: "Change", new: "Add", deleted: "Delete", moved: "Move", private: "Private changes in",
  earlier: "Earlier version of", interrupted: "Interrupted change to" };

function FileList({ files }) {
  return (
    <ul className="copy-files">
      {files.map((file, index) => (
        <li key={index}>
          {file.folder ? <strong>{file.folder} / </strong> : null}
          {file.kind ? `${verbs[file.kind]} ` : ""}{file.from ? `${file.from} to ` : ""}{file.path}
          {file.runnable ? " (can run as a program)" : ""}
          {file.reason ? <span> {file.reason}</span> : null}
        </li>
      ))}
    </ul>
  );
}

export function WorkLeft({ work }) {
  return work && <div role="alert">
    <p>These changes would be lost.</p>
    <FileList files={work.files} />
  </div>;
}

function CopyLimits() {
  const [limited, setLimited] = useState(false);
  useEffect(() => {
    api.commandIsolation().then(({ available }) => setLimited(available === false)).catch(() => {});
  }, []);
  return limited && <p className="dialog-caption">On this computer, Neo cannot run commands or tests in a copy.</p>;
}

export function FolderChoice({ decide, chat = "" }) {
  return (
    <Modal title="Another task is working in this folder." onClose={() => decide(null)}>
      {chat ? <p className="dialog-caption">For your message in “{chat}”.</p> : null}
      <p className="dialog-caption">In a copy, you decide when changes reach your folder.</p>
      <CopyLimits />
      <div className="dialog-actions">
        <button className="neo-button primary" onClick={() => decide("copy")}>Work in a copy</button>
        <button className="neo-button" onClick={() => decide("same")}>Work in the same folder</button>
      </div>
    </Modal>
  );
}

function count(n) {
  return n === 1 ? "1 file" : `${n} files`;
}

export function useFolderCopy(chatId, repoId, generating, onCombined, onUseComments) {
  const [state, setState] = useState(null);
  const [dialog, setDialog] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);
  const current = useRef(null);
  const copy = state && state.chatId === chatId ? state.copy : null;
  const owner = `${chatId}:${copy?.repo_id ?? ""}`;
  const refresh = () => setRevision((value) => value + 1);

  useLayoutEffect(() => {
    current.current = owner;
    setDialog(null);
    setError("");
    setBusy(false);
    return () => { current.current = null; };
  }, [owner]);

  useEffect(() => {
    if (!chatId || busy) return;
    let stopped = false, reading = false, timer;
    async function read() {
      if (reading) return;
      reading = true;
      let working = false;
      clearTimeout(timer);
      try {
        const next = await api.copyStatus(chatId);
        working = Boolean(next?.working);
        if (!stopped) setState({ chatId, copy: next });
      } catch (failure) {
        if (!stopped && failure.status === 404) setState(null);
      } finally {
        reading = false;
        // Only while a task works in it. What changes otherwise is told by an event, or happened
        // in another window, and is read when the person comes back to this one.
        if (!stopped && working) timer = setTimeout(read, 10000);
      }
    }
    read();
    window.addEventListener("focus", read);
    window.addEventListener("neo-copy-changed", refresh);
    return () => {
      stopped = true;
      clearTimeout(timer);
      window.removeEventListener("focus", read);
      window.removeEventListener("neo-copy-changed", refresh);
    };
  }, [chatId, repoId, generating, busy, revision]);

  function close() {
    if (busy) return;
    setDialog(null);
    setError("");
  }

  async function act(action, body) {
    if (busy) return;
    setBusy(action);
    setError("");
    try {
      if (action === "history") {
        const choices = await api.copyUndoChoices(chatId);
        if (current.current === owner) setDialog({ action, choices });
        return;
      }
      if (action === "review" || action === "changes") {
        const result = await (action === "review" ? api.copyReview(chatId) : api.copyChanges(chatId));
        if (current.current === owner) setDialog({ action, ...result });
        return;
      }
      const result = await api.changeCopy(chatId, action, body);
      if (current.current !== owner) return;
      setDialog(null);
      if (action === "start") setState({ chatId, copy: result });
      if (action === "leave") setState(null);
      if (action === "combine") onCombined(chatId, result);
      refresh();
    } catch (failure) {
      if (current.current !== owner) return;
      const detail = failure.detail;
      if (detail?.code === "copy_work") {
        setDialog({ action: "leave", work: detail });
      } else if (detail?.review) {
        setDialog({ action: "review", ...detail.review });
        setError(failure.message);
      } else if (detail?.code === "clash" && action === "bring") {
        setDialog({ ...dialog, clashes: detail.files });
      } else if (detail?.files?.length) {
        setDialog({ action: "problem", files: detail.files });
        setError(failure.message);
      } else {
        setError(failure.message);
      }
    } finally {
      if (current.current === owner) setBusy(false);
    }
  }

  const idle = !busy && !generating && !copy?.working;
  const last = copy?.last;
  const left = copy?.left_out;
  const changes = copy?.changes || [];
  const review = dialog?.action === "review";
  const paths = dialog?.clashes?.map((file) => file.path) || [];
  const remaining = dialog?.changes?.some((file) =>
    !file.reason && !paths.includes(file.path) && !paths.includes(file.from));
  const warning = error && <p className="copy-error" role="alert">{error}</p>;
  const titles = { review: "Bring into my folder", changes: "See changes", leave: "Leave this copy?",
    left: "Left out of the copy", problem: "Check these files", history: "Undo changes in your folder" };

  return {
    active: Boolean(copy),
    id: copy?.repo_id,
    menu: (closeMenu) => <>
      {last && <button type="button" className="composer-menu-action" disabled={!idle}
        onClick={() => { closeMenu(); act("history"); }}>Undo earlier changes</button>}
      <button type="button" className="composer-menu-action" disabled={!idle}
        onClick={() => {
          closeMenu();
          if (copy) setDialog({ action: "leave" });
          else act("start");
        }}>
        {copy ? "Leave the copy" : "Work in a copy"}
      </button>
      {!copy && <CopyLimits />}
    </>,
    line: <>
      {copy || busy || error ? <div className="copy-line">
        {copy && <span>{left?.fork
          ? `Your first task starts in a fresh copy of ${copy.folder}, without changes that have not been brought in.`
          : `Working in a copy of ${copy.folder}`}</span>}
        {left?.count > 0 && <button type="button" className="ahead-word" disabled={busy}
          onClick={() => setDialog({ action: "left" })}>See what was left out ({left.count})</button>}
        {busy && !dialog && <span role="status">{busy === "start" ? "Making the copy…" : "Working…"}</span>}
        {idle && changes.length > 0 && <>
          <span>{count(changes.length)} changed</span>
          <button type="button" className="ahead-word" onClick={() => act("changes")}>See changes</button>
          <button type="button" className="ahead-word is-main" onClick={() => act("review")}>Bring into my folder</button>
        </>}
        {idle && last?.undoable && <>
          <span role="status">{last.removed
            ? "Your folder has been updated."
            : `${count(last.files)} ${last.files === 1 ? "is" : "are"} in your folder now.`}</span>
          <button type="button" className="ahead-word" onClick={() => act("undo", { bring_id: last.id })}>Undo</button>
        </>}
        {last?.note?.length > 0 && <button type="button" className="ahead-word"
          onClick={() => setDialog({ action: "problem", files: last.note })}>Check files Neo could not put back</button>}
        {!dialog && warning}
      </div> : null}
      {dialog && <Modal title={titles[dialog.action]} onClose={close} wide={dialog.action === "changes"}>
        {warning}
        {dialog.action === "left" && <>
          <p>Neo left out {left?.count} files and folders. Up to 50 names are shown.</p>
          <FileList files={(left?.names || []).map((path) => ({ path }))} />
        </>}
        {dialog.action === "problem" && <FileList files={dialog.files} />}
        {dialog.action === "history" && <>
          {!dialog.choices.length && <p>There is nothing left to undo.</p>}
          {dialog.choices.map((choice) => (
            <details key={choice.id}>
              <summary>{count(choice.files.length)} · {new Date(choice.at).toLocaleString()}</summary>
              <FileList files={choice.files} />
              <button className="neo-button" disabled={!idle}
                onClick={() => act("undo", { bring_id: choice.id })}>Undo</button>
            </details>
          ))}
        </>}
        {dialog.action === "leave" && <>
          <p>Future tasks will work in your folder. You will lose the copy and its undo history.</p>
          <WorkLeft work={dialog.work} />
          <div className="dialog-actions">
            <button className="neo-button danger" disabled={busy}
              onClick={() => act("leave", { discard: dialog.work?.digest })}>
              {dialog.work ? "Delete anyway" : "Leave the copy"}
            </button>
            <button className="neo-button" disabled={busy} onClick={close}>Keep</button>
          </div>
        </>}
        {dialog.action === "changes" && <>
          <FileList files={changes} />
          <DiffView patch={dialog.patch} runId={copy?.repo_id}
            onUseComments={(text) => { if (!onUseComments(text)) return false; close(); return true; }} />
        </>}
        {review && <>
          <FileList files={dialog.changes} />
          {dialog.left_out?.length > 0 && <details>
            <summary>See what stays out</summary>
            <FileList files={dialog.left_out.map((path) => ({ path }))} />
          </details>}
          {paths.length > 0 && <>
            <p>These files could not be brought in.</p>
            <FileList files={dialog.clashes} />
          </>}
          <div className="dialog-actions">
            {paths.length ? <>
              {paths.every(Boolean) && <button className="neo-button primary" disabled={!idle}
                onClick={() => act("combine", { paths, seen: dialog.digest })}>Let Neo combine them</button>}
              {paths.every(Boolean) && <button className="neo-button" disabled={!idle || !remaining}
                onClick={() => act("bring", { seen: dialog.digest, leave_out: paths })}>Leave these out</button>}
            </> : <button className="neo-button primary" disabled={!idle || !remaining}
              onClick={() => act("bring", { seen: dialog.digest })}>Bring into my folder</button>}
            <button className="neo-button" disabled={busy} onClick={close}>Cancel</button>
          </div>
        </>}
      </Modal>}
    </>,
  };
}
