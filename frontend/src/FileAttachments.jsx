import { useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { size } from "./fileSize.js";
import Icon from "./WorkspaceIcon.jsx";
import "./workspace.css";

const nameOf = (item) => item.metadata?.relative_path || item.display_name;

/** The files of a project or a task: add one from this computer, or one Neo has already. */
export default function FileAttachments({ linkType, targetId, onOpenFile }) {
  const [files, setFiles] = useState([]);
  const [all, setAll] = useState([]);
  const [chosen, setChosen] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const input = useRef(null);

  async function load() {
    const [linked, every] = await Promise.all([api.filesList({ [`${linkType}Id`]: targetId }), api.filesList()]);
    setFiles(linked.files || []); setAll(every.files || []);
  }
  useEffect(() => { if (targetId) load().catch((err) => setError(err.message)); }, [linkType, targetId]);
  const free = all.filter((item) => !files.some((linked) => linked.id === item.id));

  async function doing(work) {
    setBusy(true); setError("");
    try { await work(); await load(); } catch (err) { setError(err.message); } finally { setBusy(false); }
  }
  async function upload(event) {
    const field = event.target;
    const [file] = field.files || [];
    if (file) await doing(() => api.uploadFile(file, { [`${linkType}Id`]: targetId }));
    field.value = "";
  }
  const add = () => doing(async () => { await api.attachFile(chosen, linkType, targetId); setChosen(""); });

  return (
    <section className="ws-section">
      <div className="ws-section-head">
        <h3 className="ws-section-title">Files</h3>
        <input ref={input} type="file" hidden onChange={upload} />
        <button className="ws-action" type="button" disabled={busy} onClick={() => input.current?.click()}><Icon name="plus" />{busy ? "Adding…" : "Add from this computer"}</button>
      </div>
      {files.length ? (
        <div className="ws-tiles">
          {files.map((item) => (
            <button type="button" className="ws-tile" key={item.id} onClick={() => onOpenFile?.(item.id)}>
              <strong>{nameOf(item)}</strong>
              <span>{size(item.size_bytes)}</span>
            </button>
          ))}
        </div>
      ) : <p className="ws-empty-line">No files here yet.</p>}
      {free.length > 0 && (
        <div className="ws-attach">
          <select value={chosen} onChange={(event) => setChosen(event.target.value)} aria-label="Add a file Neo has already">
            <option value="">Choose a file Neo has already</option>
            {free.map((item) => <option key={item.id} value={item.id}>{nameOf(item)}</option>)}
          </select>
          <button className="neo-button" type="button" disabled={!chosen || busy} onClick={add}>Add</button>
        </div>
      )}
      {error && <div className="ws-error" role="alert">{error}</div>}
    </section>
  );
}
