import { useCallback, useEffect, useState } from "react";

import { api } from "./api.js";
import Icon from "./WorkspaceIcon.jsx";

const IN_THE_COPY = "This happens in Neo's copy. Your own folder stays as it is.";
const files = (count) => `${count} ${count === 1 ? "file" : "files"}`;

export default function GitCheckpoints({ repo, compact = false }) {
  // The server keeps such points in Neo's copy only, never in the person's own folder.
  const own = repo?.access === "live";
  const [status, setStatus] = useState(null);
  const [points, setPoints] = useState([]);
  const [diff, setDiff] = useState(null);
  const [selected, setSelected] = useState(null);
  const [title, setTitle] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!repo?.id || own) return;
    const [now, kept] = await Promise.all([api.gitStatus(repo.id), api.gitCheckpoints(repo.id)]);
    setStatus(now); setPoints(kept.checkpoints || []);
  }, [own, repo?.id]);
  useEffect(() => {
    setStatus(null); setPoints([]); setDiff(null); setSelected(null); setNotice(""); setError("");
    load().catch((err) => setError(err.message));
  }, [load]);

  async function doing(work, said = "") {
    setBusy(true); setNotice(""); setError("");
    try { await work(); setNotice(said); } catch (err) { setError(err.message); } finally { setBusy(false); }
  }
  const start = () => window.confirm(`${IN_THE_COPY}\n\nStart keeping points to go back to? The first one is made now.`)
    && doing(async () => { await api.initGit(repo.id); await load(); }, "The first point is created.");
  const showChanges = (path = "") => doing(async () => setDiff((await api.gitDiff(repo.id, path)).diff || ""));
  function create(event) {
    event.preventDefault();
    if (!window.confirm(`${IN_THE_COPY}\n\nKeep the point “${title.trim()}”?`)) return;
    doing(async () => {
      await api.createGitCheckpoint(repo.id, { title: title.trim(), message: note.trim() || null });
      setTitle(""); setNote(""); setDiff(null); await load();
    }, "Point created.");
  }
  const open = (id) => doing(async () => setSelected(await api.gitCheckpoint(id)));
  function goBack(point) {
    if (!window.confirm(`${IN_THE_COPY}\n\nGo back to “${point.title}”? What has changed in the copy since the last point is lost.`)) return;
    doing(async () => { await api.restoreGitCheckpoint(point.id); setSelected(null); setDiff(null); await load(); },
      "The copy is back at that point. Build the index again to search it as it is now.");
  }

  const head = (
    <>
      <div className="ws-section-head">
        <h3 className="ws-section-title">Points to go back to</h3>
        {status?.initialized && (
          <button className="ws-action" type="button" disabled={busy} onClick={() => doing(load)}>Look again</button>
        )}
      </div>
      <p className="ws-help">
        {own
          ? "Neo works in your own folder here and leaves its Git history to you. If you add the folder as a copy, Neo can keep such points."
          : "Kept with Git in Neo's copy. Your own folder stays as it is, and nothing is uploaded."}
      </p>
    </>
  );
  if (own) return <section className="ws-section">{head}</section>;

  return (
    <>
      <section className="ws-section">
        {head}
        {status?.available === false && <div className="ws-error">Git is not installed on this computer, and Neo needs it for this.</div>}
        {status?.available && !status.initialized && (
          <button className="neo-button primary" type="button" disabled={busy} onClick={start}>{busy ? "Starting…" : "Start keeping points"}</button>
        )}
        {status?.initialized && (status.clean ? <p className="ws-empty-line">Nothing has changed since the last point.</p> : (
          <>
            <div className="ws-tiles">
              {status.changed_files.map((item) => (
                <button className="ws-tile" type="button" key={`${item.status}-${item.path}`} onClick={() => showChanges(item.path)}>
                  <strong>{item.path}</strong>
                  <span>{item.status}</span>
                </button>
              ))}
            </div>
            {!compact && (
              <form className="ws-point" onSubmit={create}>
                <div className="ws-field-row">
                  <label className="ws-field"><span>Name of the point</span><input value={title} onChange={(event) => setTitle(event.target.value)} required /></label>
                  <label className="ws-field"><span>Note</span><input value={note} onChange={(event) => setNote(event.target.value)} placeholder="Optional" /></label>
                </div>
                <button className="neo-button primary" type="submit" disabled={busy || !title.trim()}>{busy ? "One moment…" : "Keep this point"}</button>
                <button className="ws-action" type="button" disabled={busy} onClick={() => showChanges()}>Show all changes</button>
              </form>
            )}
          </>
        ))}
        {error && <div className="ws-error" role="alert">{error}</div>}
        {notice && <div className="ws-notice" role="status">{notice}</div>}
      </section>

      {diff != null && (
        <section className="ws-section">
          <div className="ws-section-head">
            <h3 className="ws-section-title">What has changed</h3>
            <button className="ws-action" type="button" onClick={() => setDiff(null)}>Close</button>
          </div>
          <pre className="ws-pre ws-output">{diff || "Nothing to compare yet: this file is new."}</pre>
        </section>
      )}

      {points.length > 0 && (
        <section className="ws-section">
          <div className="ws-section-head"><h3 className="ws-section-title">Points so far</h3></div>
          <div className="ws-tiles">
            {points.map((item) => (
              <button className="ws-tile" type="button" key={item.id} onClick={() => open(item.id)}>
                <strong>{item.title}</strong>
                <span>{files(item.changed_files.length)}</span>
                <span>{new Date(item.created_at).toLocaleString()}</span>
              </button>
            ))}
          </div>
        </section>
      )}

      {selected && (
        <section className="ws-section">
          <div className="ws-section-head">
            <h3 className="ws-section-title">{selected.checkpoint.title}</h3>
            <button className="ws-action" type="button" onClick={() => setSelected(null)}>Close</button>
          </div>
          {selected.checkpoint.message && <p className="ws-help">{selected.checkpoint.message}</p>}
          <pre className="ws-pre ws-output">
            {selected.checkpoint.stats?.summary || selected.checkpoint.changed_files.map((item) => item.path).join("\n") || "No files changed."}
          </pre>
          <button className="neo-button danger" type="button" disabled={busy} onClick={() => goBack(selected.checkpoint)}>
            <Icon name="back" />
            Go back to this point
          </button>
        </section>
      )}
    </>
  );
}
