import { useCallback, useEffect, useState } from "react";

import { api } from "./api.js";
import { COPY_FAILED_MESSAGE, copyText } from "./clipboard.js";
import Icon from "./WorkspaceIcon.jsx";
import "./workspace.css";

/** What a text of Neo's is, as a person would call it. */
export const kindOf = (type) => (type === "patch_proposal" ? "suggested change" : String(type || "").replaceAll("_", " "));

/** A suggested change cut into its files. */
export function filesOf(content) {
  const fenced = String(content || "").match(/```diff\s*\n([\s\S]*?)```/i)?.[1] || "";
  return fenced.split(/(?=^diff --git )/m).filter(Boolean).map((diff) => {
    const match = diff.match(/^diff --git a\/(\S+) b\/(\S+)/m);
    return { path: match?.[2] || "A file", isNew: diff.includes("new file mode 100644"), diff: diff.trim() };
  });
}

export default function ArtifactsPanel({ taskId = null, projectId = null, agentRunId = null, refreshKey = 0, showAll = false, onApplied = null }) {
  const [artifacts, setArtifacts] = useState([]);
  const [selected, setSelected] = useState(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [validation, setValidation] = useState(null);
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    if (!taskId && !projectId && !agentRunId && !showAll) return;
    const data = await api.artifactsList({ taskId, projectId, agentRunId });
    setArtifacts(data.artifacts || []);
  }, [taskId, projectId, agentRunId, refreshKey, showAll]);
  useEffect(() => { load().catch((err) => setError(err.message)); }, [load]);

  async function doing(work) {
    setBusy(true); setNotice(""); setError("");
    try { await work(); } catch (err) { setError(err.message); } finally { setBusy(false); }
  }
  const open = (id) => doing(async () => { setSelected((await api.artifact(id)).artifact); setValidation(null); });
  const copy = () => doing(async () => {
    if (await copyText(selected.content)) setNotice("Copied."); else setError(COPY_FAILED_MESSAGE);
  });
  const check = () => doing(async () => {
    setValidation(null);
    const result = await api.validatePatchApply(selected.id);
    setValidation(result);
    if (!result.valid) setError(result.errors.join(" ") || "This no longer fits the files.");
  });
  async function change() {
    if (!validation?.valid || !window.confirm(`${validation.warnings.join(" ")}\n\nMake these changes?`)) return;
    await doing(async () => {
      const result = await api.applyPatch(selected.id);
      setValidation(null);
      setNotice("Changed. No tests were run.");
      onApplied?.(result.file, result.application);
    });
  }

  const suggestion = selected?.artifact_type === "patch_proposal";
  const parts = suggestion ? filesOf(selected.content) : [];
  return (
    <section className="ws-section">
      <div className="ws-section-head"><h3 className="ws-section-title">What Neo wrote</h3></div>
      {artifacts.length ? (
        <div className="ws-tiles">
          {artifacts.map((item) => (
            <button className="ws-tile" type="button" key={item.id} aria-expanded={selected?.id === item.id} onClick={() => (selected?.id === item.id ? setSelected(null) : open(item.id))}>
              <strong>{item.title}</strong>
              <span>{kindOf(item.artifact_type)}</span>
            </button>
          ))}
        </div>
      ) : <p className="ws-empty-line">Nothing written yet.</p>}

      {selected && (
        <div className="ws-opened">
          <div className="ws-section-head">
            <h4 className="ws-section-title">{selected.title}</h4>
            <span className="ws-toolbar-actions">
              <button className="ws-action" type="button" onClick={copy}><Icon name="copy" />Copy</button>
              <a className="ws-action" href={api.artifactDownloadUrl(selected.id)}><Icon name="download" />Download</a>
              <button className="ws-action" type="button" onClick={() => setSelected(null)}>Close</button>
            </span>
          </div>
          {parts.length ? parts.map((part) => (
            <figure className="ws-part" key={part.path}>
              <figcaption>{part.path}{part.isNew ? ", a new file" : ""}</figcaption>
              <pre className="ws-pre ws-output">{part.diff}</pre>
            </figure>
          )) : <pre className="ws-pre ws-output">{selected.content}</pre>}
          {suggestion && (
            <>
              <p className="ws-help">
                {validation?.valid
                  ? `It fits. ${validation.warnings.join(" ")}`
                  : "Nothing has changed yet. First Neo checks whether this still fits, and says whose files it changes."}
              </p>
              {validation?.valid
                ? <button className="neo-button primary" type="button" onClick={change} disabled={busy}>{busy ? "One moment…" : "Make the change"}</button>
                : <button className="neo-button" type="button" onClick={check} disabled={busy}>{busy ? "Checking…" : "Check it"}</button>}
            </>
          )}
        </div>
      )}
      {error && <div className="ws-error" role="alert">{error}</div>}
      {notice && <div className="ws-notice" role="status">{notice}</div>}
    </section>
  );
}
