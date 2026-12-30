import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { fileState } from "./documents.js";
import ArtifactsPanel from "./ArtifactsPanel.jsx";
import PatchApplications from "./PatchApplications.jsx";
import { size } from "./fileSize.js";
import Icon from "./WorkspaceIcon.jsx";
import BackToList from "./BackToList.jsx";
import "./workspace.css";

function shortTime(iso) {
  if (!iso) return "";
  const value = new Date(iso);
  if (Number.isNaN(value.getTime())) return "";
  return value.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

export default function Files({ initialFileId = null }) {
  const [files, setFiles] = useState([]);
  // Until the first answer nothing is known, so nothing is called empty.
  const [loaded, setLoaded] = useState(false);
  const [selected, setSelected] = useState(null);
  const [links, setLinks] = useState([]);
  const [query, setQuery] = useState("");
  const [extension, setExtension] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [projects, setProjects] = useState([]);
  const [tasks, setTasks] = useState([]);
  const [patchObjective, setPatchObjective] = useState("");
  const [patchProjectId, setPatchProjectId] = useState("");
  const [patchTaskId, setPatchTaskId] = useState("");
  const [artifactRefresh, setArtifactRefresh] = useState(0);
  const [applicationRefresh, setApplicationRefresh] = useState(0);
  const [tab, setTab] = useState("preview");
  // Trash holds deleted files until they are restored or deleted permanently.
  const [inTrash, setInTrash] = useState(false);
  const input = useRef(null);
  // A reload after a delete or restore lists the view on screen when it finishes, not
  // the one it started in: switching to Trash mid-delete must not show the Files list.
  // Only the newest answer may land, or a slow earlier one would overwrite it.
  const view = useRef({ query, extension, inTrash });
  view.current = { query, extension, inTrash };
  const latestLoad = useRef(0);
  // Likewise, an action that finishes late closes the open file only if it is still
  // the one the action was for, not one opened in the meantime (even the same file,
  // reopened from Trash).
  const openFile = useRef(null);
  openFile.current = selected;

  function close(wasFor) {
    if (openFile.current && wasFor(openFile.current)) { setSelected(null); setLinks([]); }
  }

  const load = useCallback(async () => {
    const ticket = ++latestLoad.current;
    const shown = view.current;
    const data = await api.filesList({ q: shown.query, extension: shown.extension, trashed: shown.inTrash });
    if (ticket === latestLoad.current) { setFiles(data.files || []); setLoaded(true); }
  }, []);

  async function open(fileId) {
    const data = await api.file(fileId);
    setSelected(data.file); setLinks(data.links || []); setError(""); setNotice("");
  }

  // A document is read in the background after it is added.
  const readingId = selected?.metadata?.reading === "waiting" ? selected.id : null;
  useEffect(() => {
    if (!readingId) return undefined;
    const timer = setInterval(() => {
      api.file(readingId).then(({ file, progress }) => {
        setSelected((current) => (current?.id === readingId ? { ...file, progress } : current));
      }).catch(() => {});
    }, 1000);
    return () => clearInterval(timer);
  }, [readingId]);

  function openTrashed(item) {
    // A file in Trash is shown from its list row: it is no live file to fetch.
    setSelected(item); setLinks([]); setTab("preview"); setError(""); setNotice("");
  }

  function showTrash(next) {
    setInTrash(next); setSelected(null); setLinks([]); setError(""); setNotice("");
  }

  useEffect(() => { load().catch((err) => setError(err.message)); }, [load, query, extension, inTrash]);
  useEffect(() => {
    Promise.all([api.projectsList({ limit: 100 }), api.tasksList({ limit: 100 })])
      .then(([projectData, taskData]) => {
        setProjects(projectData.projects || []); setTasks(taskData.tasks || []);
      }).catch(() => {});
  }, []);
  useEffect(() => { if (initialFileId) open(initialFileId).catch((err) => setError(err.message)); }, [initialFileId]);

  async function upload(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    setBusy(true); setError("");
    try { const data = await api.uploadFile(file); await load(); await open(data.file.id); }
    catch (err) { setError(err.message); }
    finally { setBusy(false); event.target.value = ""; }
  }

  async function summarize() {
    setBusy(true);
    try { await api.summarizeFile(selected.id); await open(selected.id); await load(); }
    catch (err) { setError(err.message); } finally { setBusy(false); }
  }

  async function remove() {
    const target = selected;
    if (!window.confirm(`Move ${target.display_name} to Trash? You can restore it from Trash.`)) return;
    try { await api.deleteFile(target.id); close((open) => open === target); setNotice("Moved to Trash."); await load(); }
    catch (err) { setError(err.message); }
  }

  async function restore() {
    const target = selected;
    try { await api.restoreFile(target.id); close((open) => open === target); setNotice("Restored to Files."); await load(); }
    catch (err) { setError(err.message); }
  }

  async function purge() {
    const target = selected;
    if (!window.confirm(
      `Delete ${target.display_name} permanently? Neo's stored copy is removed and cannot be restored. ` +
      "Anything else that uses the same file, such as a gallery image or a note, keeps it.",
    )) return;
    try { await api.deleteFilePermanently(target.id); close((open) => open === target); setNotice("Deleted permanently."); await load(); }
    catch (err) { setError(err.message); }
  }

  async function emptyTrash() {
    const trashed = new Set(files.map((item) => item.id));
    const count = trashed.size;
    if (!window.confirm(
      `Empty Trash? ${count} file${count === 1 ? " is" : "s are"} deleted permanently and cannot be restored. ` +
      "Anything else that uses one of them keeps it.",
    )) return;
    try { await api.emptyFilesTrash(); close((open) => trashed.has(open.id)); setNotice("Trash emptied."); await load(); }
    catch (err) { setError(err.message); }
  }

  async function proposePatch() {
    if (!selected || !patchObjective.trim()) return;
    setBusy(true); setError(""); setNotice("");
    try {
      const data = await api.proposePatch({
        objective: patchObjective.trim(), file_ids: [selected.id],
        project_id: patchProjectId || null, task_id: patchTaskId || null,
      });
      setArtifactRefresh((value) => value + 1);
      setNotice(data.artifact.artifact_type === "patch_proposal"
        ? "The suggestion is ready below. The file has not been changed."
        : "Neo could not write a change it can rely on, so it wrote a review instead.");
    } catch (err) { setError(err.message); } finally { setBusy(false); }
  }

  const extensions = [...new Set(files.map((item) => item.extension).filter(Boolean))].sort();
  const filtered = Boolean(query || extension);
  // Nothing added yet: the first step stands in the middle, as the one button.
  const bare = loaded && !inTrash && !filtered && files.length === 0;
  const name = selected ? selected.metadata?.relative_path || selected.display_name : "";
  // A file in Trash can be read, restored or deleted, nothing else.
  const TABS = inTrash ? [["preview", "Preview", null]] : [
    ["preview", "Preview", null],
    ["summary", "Summary", null],
    ["links", "Links", links.length],
    ["patch", "Suggest a change", null],
  ];

  const about = selected ? fileState(selected, "") : {};

  return (
    <div className={`ws${selected ? " is-open" : files.length || filtered ? "" : " is-bare"}`}>
      <aside className="ws-rail">
        <header className="ws-rail-head">
          <div className="ws-rail-top">
            <h1 className="ws-rail-title">{inTrash ? "Trash" : "Files"}</h1>
            <button className="ws-action" type="button" aria-pressed={inTrash} onClick={() => showTrash(!inTrash)}>
              <Icon name={inTrash ? "back" : "trash"} />
              {inTrash ? "Back to Files" : "Trash"}
            </button>
          </div>
          <input ref={input} type="file" hidden onChange={upload} />
          {inTrash ? (
            <button className="neo-button danger" type="button" disabled={busy || files.length === 0} onClick={emptyTrash}>
              <Icon name="trash" />
              Empty Trash
            </button>
          ) : bare || (!loaded && !error) ? null : (
            /* With a file open the work is in that file, so adding another steps back. */
            <button className={`neo-button${selected ? "" : " primary"}`} type="button" disabled={busy} onClick={() => input.current?.click()}>
              <Icon name="plus" />
              Add a file
            </button>
          )}
          {notice && !selected && <p className="ws-help" role="status">{notice}</p>}
        </header>

        {files.length || filtered ? (
          <div className="ws-filters">
            <div className="ws-search">
              <Icon name="search" />
              <input
                value={query}
                onChange={(event) => setQuery(event.target.value)}
                placeholder="Search names and text"
                aria-label="Search files"
              />
              {query && (
                <button className="ws-search-clear" type="button" onClick={() => setQuery("")} aria-label="Clear search">
                  <Icon name="close" />
                </button>
              )}
            </div>
            <div className="ws-filter-row">
              <select value={extension} onChange={(event) => setExtension(event.target.value)} aria-label="Filter by type">
                <option value="">All kinds</option>
                {extensions.map((item) => <option key={item}>{item}</option>)}
              </select>
            </div>
          </div>
        ) : null}

        {files.length ? <p className="ws-count">{files.length} file{files.length === 1 ? "" : "s"}</p> : null}
        <div className="ws-list">
          {files.length === 0 ? (
            filtered && loaded ? <div className="ws-list-empty"><p>No file matches.</p></div> : null
          ) : files.map((item) => (
            <button
              type="button"
              key={item.id}
              className={`ws-row ${selected?.id === item.id ? "active" : ""}`}
              onClick={() => (inTrash ? openTrashed(item) : open(item.id))}
            >
              <span className="ws-row-head">
                <span className="ws-row-title">{item.metadata?.relative_path || item.display_name}</span>
                <time className="ws-row-time">{shortTime(item.updated_at)}</time>
              </span>
              <span className="ws-facts">
                <span>{(item.extension || "file").replace(/^\./, "").toUpperCase()}</span>
                <span>{size(item.size_bytes)}</span>
              </span>
            </button>
          ))}
        </div>
      </aside>

      <section className="ws-main">
        {!selected ? (
          <div className="ws-blank">
            {!loaded ? null : bare ? (
              <>
                <h2>No files yet</h2>
                <p>Add a document or some code, and Neo can show you what is in it, sum it up and suggest changes. Neo keeps a copy of its own.</p>
                <button className="neo-button primary" type="button" disabled={busy} onClick={() => input.current?.click()}>
                  <Icon name="plus" />
                  Add a file
                </button>
              </>
            ) : inTrash ? (
              <>
                <h2>{files.length || filtered ? "Choose a file" : "Trash is empty"}</h2>
                <p>{files.length || filtered
                  ? "You can read it, put it back, or delete it for good."
                  : "A file you delete waits here until you restore it or empty Trash."}</p>
              </>
            ) : (
              <>
                <h2>Choose a file</h2>
                <p>Neo shows you what is in it, sums it up and can suggest changes.</p>
              </>
            )}
            {error && <div className="ws-error" role="alert">{error}</div>}
          </div>
        ) : (
          <>
            <BackToList to={inTrash ? "Trash" : "Files"} onBack={() => { setSelected(null); setLinks([]); setNotice(""); }} />
            <div className="ws-toolbar">
              <div className="ws-toolbar-state">
                <span className="ws-toolbar-title">{name}</span>
                <span>{selected.mime_type || "Unknown kind"}</span>
                <span>{size(selected.size_bytes)}</span>
              </div>
              {inTrash ? (
                <div className="ws-toolbar-actions">
                  <button className="ws-action" type="button" onClick={restore}>
                    <Icon name="restore" />
                    Restore
                  </button>
                  <button className="ws-action danger" type="button" onClick={purge}>
                    <Icon name="trash" />
                    Delete permanently
                  </button>
                </div>
              ) : (
                <div className="ws-toolbar-actions">
                  <a className="ws-action" href={api.fileDownloadUrl(selected.id)}>
                    <Icon name="download" />
                    Download
                  </a>
                  <button className="ws-action danger" type="button" onClick={remove}>
                    <Icon name="trash" />
                    Delete
                  </button>
                </div>
              )}
            </div>

            <nav className="ws-tabs" aria-label="File sections">
              {TABS.map(([key, label, count]) => (
                <button
                  key={key}
                  type="button"
                  className={`ws-tab ${tab === key ? "on" : ""}`}
                  aria-pressed={tab === key}
                  onClick={() => setTab(key)}
                >
                  {label}
                  {count ? <span className="ws-tab-count">{count}</span> : null}
                </button>
              ))}
            </nav>

            <div className="ws-stage">
              <div className="ws-doc wide">
                {tab === "preview" && (
                  <section className="ws-section">
                    {selected.extracted_text
                      ? <pre className="ws-pre">{selected.extracted_text}</pre>
                      : <p className="ws-empty-line" role="status">{about.busy || selected.metadata?.problem
                        ? about.text
                        : `Neo cannot show this kind of file here.${inTrash ? "" : " Download it to open it."}`}</p>}
                  </section>
                )}

                {tab === "summary" && (
                  <section className="ws-section">
                    <div className="ws-section-head">
                      <h3 className="ws-section-title">Summary</h3>
                      <button
                        className="ws-action"
                        type="button"
                        disabled={busy || !selected.extracted_text}
                        onClick={summarize}
                      >
                        <Icon name="describe" />
                        {selected.summary ? "Sum it up again" : "Sum it up"}
                      </button>
                    </div>
                    {selected.summary
                      ? <p className="ws-help">{selected.summary}</p>
                      : <p className="ws-empty-line">{selected.extracted_text
                        ? "No summary yet."
                        : about.busy ? about.text
                          : "Neo cannot read the text of this kind of file, so there is nothing to sum up."}</p>}

                    {selected.metadata?.source === "local_repo" && (
                      <>
                        <div className="ws-section-head">
                          <h3 className="ws-section-title">Where it comes from</h3>
                        </div>
                        <dl className="ws-origin">
                          <dt>Repository</dt><dd>{selected.metadata.repo_name || selected.metadata.repo_id}</dd>
                          <dt>Path</dt><dd>{selected.metadata.relative_path}</dd>
                          <dt>Original</dt><dd>{selected.metadata.original_path}</dd>
                          <dt>SHA-256</dt><dd>{selected.sha256}</dd>
                        </dl>
                      </>
                    )}
                  </section>
                )}

                {tab === "links" && (
                  <section className="ws-section">
                    <div className="ws-section-head">
                      <h3 className="ws-section-title">Used in</h3>
                    </div>
                    {links.length ? (
                      <div className="ws-tiles">
                        {links.map((link) => (
                          <div className="ws-tile" key={link.id}>
                            <strong>{link.title || link.target_id}</strong>
                            <span>{link.link_type}</span>
                          </div>
                        ))}
                      </div>
                    ) : <p className="ws-empty-line">No project, task or note uses this file yet.</p>}
                  </section>
                )}

                {tab === "patch" && (
                  <>
                    <section className="ws-section">
                      <div className="ws-section-head">
                        <h3 className="ws-section-title">Suggest a change</h3>
                      </div>
                      <p className="ws-help">
                        Say what should be different. Neo writes the change down for you to look at, and
                        leaves the file as it is.
                      </p>
                      <textarea
                        className="ws-textarea"
                        value={patchObjective}
                        onChange={(event) => setPatchObjective(event.target.value)}
                        placeholder="For example: shorten the introduction to three sentences"
                        aria-label="What should be different"
                      />
                      <div className="ws-field-row">
                        <label className="ws-field">
                          <span>Project</span>
                          <select value={patchProjectId} onChange={(event) => setPatchProjectId(event.target.value)}>
                            <option value="">No project</option>
                            {projects.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
                          </select>
                        </label>
                        <label className="ws-field">
                          <span>Task</span>
                          <select value={patchTaskId} onChange={(event) => setPatchTaskId(event.target.value)}>
                            <option value="">No task</option>
                            {tasks.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
                          </select>
                        </label>
                      </div>
                      <button
                        className="neo-button primary"
                        type="button"
                        disabled={busy || !patchObjective.trim() || !selected.extracted_text}
                        onClick={proposePatch}
                      >
                        Write the suggestion
                      </button>
                      {notice && <div className="ws-notice" role="status">{notice}</div>}
                    </section>

                    <ArtifactsPanel
                      taskId={patchTaskId || null}
                      projectId={patchProjectId || null}
                      refreshKey={artifactRefresh}
                      showAll
                      onApplied={async () => {
                        await open(selected.id); await load(); setApplicationRefresh((value) => value + 1);
                      }}
                    />
                    <PatchApplications
                      fileId={selected.id}
                      repoId={selected.metadata?.repo_id || null}
                      refreshKey={applicationRefresh}
                    />
                  </>
                )}

                {error && <div className="ws-error" role="alert">{error}</div>}
              </div>
            </div>
          </>
        )}
      </section>
    </div>
  );
}
