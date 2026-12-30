import { useCallback, useEffect, useState } from "react";

import { api } from "./api.js";
import { CodeList, counted, Kinds } from "./CodebaseIndex.jsx";
import Icon from "./WorkspaceIcon.jsx";

const TABS = [["definitions", "Where it is"], ["references", "Where it is used"], ["document", "In one file"], ["related", "Related files"]];

export default function SymbolAwareness({ repo, repoFiles, onOpenFile, compact }) {
  const [status, setStatus] = useState(null);
  const [tab, setTab] = useState("definitions");
  const [name, setName] = useState("");
  const [repoFileId, setRepoFileId] = useState("");
  const [items, setItems] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadStatus = useCallback(async () => {
    if (!repo?.id) return;
    setStatus(await api.symbolAwareness(repo.id));
  }, [repo?.id]);
  useEffect(() => { setItems(null); setError(""); loadStatus().catch((err) => setError(err.message)); }, [loadStatus]);
  useEffect(() => {
    if (!repoFiles?.some((file) => file.id === repoFileId)) setRepoFileId(repoFiles?.[0]?.id || "");
  }, [repoFileId, repoFiles]);

  async function doing(work) {
    setBusy(true); setError("");
    try { await work(); } catch (err) { setError(err.message); } finally { setBusy(false); }
  }
  const ready = ["ready", "partial"].includes(status?.status);
  const build = () => doing(async () => setStatus(await api.buildSymbolAwareness(repo.id, ready)));
  const byName = tab === "definitions" || tab === "references";
  function search(event) {
    event.preventDefault();
    doing(async () => {
      if (tab === "definitions") setItems((await api.symbolDefinitions(repo.id, name.trim())).definitions || []);
      else if (tab === "references") setItems((await api.symbolReferencesByName(repo.id, name.trim())).references || []);
      else if (tab === "document") setItems((await api.documentSymbols(repo.id, repoFileId)).symbols || []);
      else setItems((await api.relatedCodeFiles(repo.id, repoFileId)).related_files || []);
    });
  }

  const stats = status?.stats || {};
  return (
    <section className="ws-section">
      <div className="ws-section-head">
        <h3 className="ws-section-title">Connections</h3>
        <button className="ws-action" type="button" disabled={busy} onClick={build}>
          <Icon name={ready ? "refresh" : "link"} />
          {ready ? "Find them again" : "Find the connections"}
        </button>
      </div>
      {ready ? (
        <p className="ws-facts">
          <span>{counted(stats.reference_count, "use", "uses")} of a name</span>
          <span>{stats.resolved_reference_count || 0} traced</span>
          <span>{counted(stats.related_file_count, "related file", "related files")}</span>
        </p>
      ) : <p className="ws-help">Neo can also find out which code uses which.</p>}
      {error && <div className="ws-error" role="alert">{error}</div>}
      {ready && !compact && (
        <>
          <Kinds list={TABS} value={tab} label="What to find" onChange={(next) => { setTab(next); setItems(null); }} />
          <form className="ws-find" onSubmit={search}>
            {byName ? (
              <input value={name} onChange={(event) => setName(event.target.value)} placeholder="Name of a function or class" aria-label="Name of a function or class" />
            ) : (
              <select value={repoFileId} onChange={(event) => setRepoFileId(event.target.value)} aria-label="File">
                {(repoFiles || []).map((file) => <option key={file.id} value={file.id}>{file.relative_path}</option>)}
              </select>
            )}
            <button className="neo-button" type="submit" disabled={busy || (byName ? !name.trim() : !repoFileId)}>Find</button>
          </form>
          {items && (items.length
            ? <CodeList items={items} onOpen={(item) => onOpenFile?.(item.file_id || item.source_file_id || item.target_file_id)} />
            : <p className="ws-empty-line ws-none">Nothing found.</p>)}
        </>
      )}
    </section>
  );
}
