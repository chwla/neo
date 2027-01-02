import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { Modal } from "./App.jsx";
import CodebaseIndex from "./CodebaseIndex.jsx";
import FolderBrowser from "./FolderBrowser.jsx";
import GitCheckpoints from "./GitCheckpoints.jsx";
import TestRunner from "./TestRunner.jsx";
import Icon from "./WorkspaceIcon.jsx";
import BackToList from "./BackToList.jsx";
import "./workspace.css";

function formatBytes(value) {
  if (value < 1024) return `${value} B`;
  if (value < 1024 * 1024) return `${(value / 1024).toFixed(1)} KB`;
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

const filesIn = (repo) => `${repo.indexed_file_count} ${repo.indexed_file_count === 1 ? "file" : "files"}`;
/** Whether what Neo changes is the person's own folder. */
const whereItWorks = (repo) => (repo.access === "live" ? "Neo works in it" : "Neo works on a copy");

/** Looking for the folder instead of typing where it is. */
function ChooseFolder({ onChoose, onClose }) {
  const [view, setView] = useState(null);
  return (
    <Modal title="Choose a folder" onClose={onClose} className="open-folder">
      <div className="open-folder-body">
        <FolderBrowser onSelect={onChoose} onViewChange={setView} selectLabel="Choose"
          selectTitle={(entry) => `Choose ${entry.display_path || entry.path}`} />
        <div className="open-folder-actions">
          {view?.display_path && <p className="open-folder-selected">You are in <code>{view.display_path}</code></p>}
          <button className="ws-primary" type="button" onClick={() => onChoose(view.path)} disabled={!view?.can_attach}>
            Choose this folder
          </button>
        </div>
      </div>
    </Modal>
  );
}

export default function Repos({ onOpenFile, projectId = null, compact = false }) {
  const [repos, setRepos] = useState([]);
  const [selected, setSelected] = useState(null);
  const [files, setFiles] = useState([]);
  const [path, setPath] = useState("");
  const [name, setName] = useState("");
  const [access, setAccess] = useState("");
  const [query, setQuery] = useState("");
  const [extension, setExtension] = useState("");
  const [language, setLanguage] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState("");
  const [unread, setUnread] = useState("");
  const [projects, setProjects] = useState([]);
  const [selectedProjectId, setSelectedProjectId] = useState("");
  const [registering, setRegistering] = useState(false);
  const [tab, setTab] = useState("files");
  const [choosing, setChoosing] = useState(false);

  const loadRepos = useCallback(async () => {
    const data = await api.reposList({ projectId });
    setRepos(data.repos || []);
  }, [projectId]);

  const asked = useRef(0);
  const shown = useRef(null);
  shown.current = selected?.id ?? null;
  const loadFiles = useCallback(async (repoId) => {
    if (!repoId) return;
    const turn = ++asked.current;
    try {
      const data = await api.repoFiles(repoId, { q: query, extension, language });
      if (turn !== asked.current) return;
      setFiles(data.files || []);
      setUnread("");
    } catch (error) {
      // Never another folder's files, or those of the search before, under this one's name.
      if (turn !== asked.current) return;
      setFiles([]);
      setUnread(error.message);
    }
  }, [extension, language, query]);

  useEffect(() => { loadRepos().catch((error) => setMessage(error.message)); }, [loadRepos]);
  useEffect(() => {
    if (!compact) api.projectsList({ limit: 100 }).then((data) => setProjects(data.projects || [])).catch(() => {});
  }, [compact]);
  useEffect(() => { asked.current += 1; setFiles([]); setUnread(""); }, [selected?.id]);
  useEffect(() => {
    if (selected?.id) loadFiles(selected.id);
  }, [loadFiles, selected?.id]);

  async function register(event) {
    event.preventDefault();
    if (!path.trim() || !access) return;
    setBusy(true); setMessage("");
    try {
      const data = await api.registerRepo({
        path: path.trim(), name: name.trim() || null,
        project_id: projectId || selectedProjectId || null, confirm: true, access,
      });
      setPath(""); setName(""); setAccess(""); setSelected(data.repo); setRegistering(false);
      await loadRepos();
      if (shown.current === data.repo.id) await loadFiles(data.repo.id); // the person may have gone on
      setMessage(access === "live"
        ? "Added. Neo works in this folder itself."
        : "Added. Neo works on a copy, and your folder stays as it is.");
    } catch (error) { setMessage(error.message); }
    finally { setBusy(false); }
  }

  async function remove() {
    if (!selected || !window.confirm(`Take ${selected.name} off the list? The folder on your computer stays as it is.`)) return;
    await api.deleteRepo(selected.id); setSelected(null); setFiles([]); await loadRepos();
  }

  const extensions = [...new Set(files.map((item) => item.relative_path.split(".").pop()).filter(Boolean))].sort();
  const languages = [...new Set(files.map((item) => item.language).filter(Boolean))].sort();

  const registerForm = (
    <form className="ws-register" onSubmit={register}>
      <div className="ws-folder">
        <label className="ws-field">
          <span>Where the folder is</span>
          <input
            value={path}
            onChange={(event) => setPath(event.target.value)}
            placeholder="The whole path, for example /home/me/my-app"
          />
        </label>
        <button className="neo-button" type="button" onClick={() => setChoosing(true)}>Choose…</button>
      </div>
      {choosing && (
        <ChooseFolder onChoose={(chosen) => { setPath(chosen); setChoosing(false); }} onClose={() => setChoosing(false)} />
      )}
      <label className="ws-field">
        <span>Name</span>
        <input value={name} onChange={(event) => setName(event.target.value)} placeholder="Optional" />
      </label>
      {!compact && (
        <label className="ws-field">
          <span>Project</span>
          <select value={selectedProjectId} onChange={(event) => setSelectedProjectId(event.target.value)}>
            <option value="">No project</option>
            {projects.map((project) => <option key={project.id} value={project.id}>{project.title}</option>)}
          </select>
        </label>
      )}
      {/* Neither is chosen beforehand: it decides whether the person's own files change. */}
      <div role="radiogroup" aria-label="Where Neo works" className="ws-choices">
        {[
          ["live", "Work in this folder", "What Neo changes, it changes there."],
          ["managed", "Work on a copy", "Your folder stays as it is until you bring a change over, and Neo can keep points to go back to."],
        ].map(([kind, label, help]) => (
          <label className="ws-consent" key={kind}>
            <input type="radio" name="repo-access" checked={access === kind} onChange={() => setAccess(kind)} />
            <span><strong>{label}</strong> {help}</span>
          </label>
        ))}
      </div>
      <button className="neo-button primary" type="submit" disabled={busy || !path.trim() || !access}>
        {busy ? "Reading the folder…" : "Add the folder"}
      </button>
    </form>
  );

  const detail = !selected ? (
    <div className="ws-blank">
      <h2>Your code, in one place</h2>
      <p>Add a folder with code to search it, run its tests and let Neo work on it.</p>
    </div>
  ) : (
    <>
      <BackToList to="Repositories" onBack={() => setSelected(null)} />
      <div className="ws-toolbar">
        <div className="ws-toolbar-state">
          <span className="ws-toolbar-title">{selected.name}</span>
          <span>{filesIn(selected)}</span>
          <span>{formatBytes(selected.total_bytes)}</span>
          <span>{whereItWorks(selected)}</span>
        </div>
        <div className="ws-toolbar-actions">
          <button className="ws-action danger" type="button" onClick={remove}>
            <Icon name="trash" />
            Remove
          </button>
        </div>
      </div>

      <nav className="ws-tabs" aria-label="Repository sections">
        {[["files", "Files", files.length], ["index", "Index", null], ["tests", "Tests", null], ["git", "Go back", null]].map(
          ([key, label, count]) => (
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
          ),
        )}
      </nav>

      <div className="ws-stage">
        <div className="ws-doc wide">
          {tab === "files" && (
            <section className="ws-section">
              <div className="ws-filter-row ws-repo-filters">
                <div className="ws-search">
                  <Icon name="search" />
                  <input
                    value={query}
                    onChange={(event) => setQuery(event.target.value)}
                    placeholder="Search names and text"
                    aria-label="Search the files of this folder"
                  />
                </div>
                <select value={extension} onChange={(event) => setExtension(event.target.value)} aria-label="Kind of file">
                  <option value="">Every kind</option>
                  {extensions.map((item) => <option key={item}>{item}</option>)}
                </select>
                <select value={language} onChange={(event) => setLanguage(event.target.value)} aria-label="Language">
                  <option value="">Every language</option>
                  {languages.map((item) => <option key={item}>{item}</option>)}
                </select>
              </div>
              {files.length === 0 ? (
                <p className="ws-empty-line" role={unread ? "alert" : undefined}>{unread || "No files match."}</p>
              ) : (
                <div className="ws-tiles">
                  {files.map((item) => (
                    <button type="button" key={item.id} className="ws-tile" onClick={() => onOpenFile?.(item.file_id)}>
                      <strong>{item.relative_path}</strong>
                      <span>{item.language || "text"}</span>
                      <span>{formatBytes(item.size_bytes)}</span>
                    </button>
                  ))}
                </div>
              )}
              <p className="ws-help">
                {selected.indexed_at ? `Read on ${new Date(selected.indexed_at).toLocaleString()}` : "Not read yet"}
                {" · "}left out: {selected.metadata.ignored_files || 0} files and {selected.metadata.ignored_dirs || 0} folders
                {selected.metadata.large_files ? `, and ${selected.metadata.large_files} too large to list` : ""}
                {selected.metadata.unread_dirs ? `. ${selected.metadata.unread_dirs === 1 ? "One folder" : `${selected.metadata.unread_dirs} folders`} could not be opened` : ""}
                {selected.metadata.more ? ". This is a large folder, so the list shows only part of it. Neo can work with all of it." : ""}
              </p>
            </section>
          )}
          {tab === "index" && <CodebaseIndex repo={selected} repoFiles={files} onOpenFile={onOpenFile} compact={compact} />}
          {tab === "tests" && <TestRunner repo={selected} compact={compact} />}
          {tab === "git" && <GitCheckpoints repo={selected} compact={compact} />}
        </div>
      </div>
    </>
  );

  // Inside a project the page chrome belongs to the project, so render a flat section.
  if (compact) {
    return (
      <div>
        <section className="ws-section">
          <div className="ws-section-head">
            <h3 className="ws-section-title">Repositories</h3>
            <button className="ws-action" type="button" onClick={() => setRegistering((value) => !value)}>
              {!registering && <Icon name="plus" />}
              {registering ? "Cancel" : "Add"}
            </button>
          </div>
          {registering && registerForm}
          {repos.length === 0 ? (
            <p className="ws-empty-line">No code folders yet.</p>
          ) : (
            <div className="ws-tiles">
              {repos.map((repo) => (
                <button
                  type="button"
                  key={repo.id}
                  className="ws-tile"
                  onClick={() => setSelected(selected?.id === repo.id ? null : repo)}
                >
                  <strong>{repo.name}</strong>
                  <span>{filesIn(repo)}</span>
                  <span>{formatBytes(repo.total_bytes)}</span>
                </button>
              ))}
            </div>
          )}
          {message && <div className="ws-notice">{message}</div>}
        </section>
        {selected && (
          <>
            <CodebaseIndex repo={selected} repoFiles={files} onOpenFile={onOpenFile} compact />
            <TestRunner repo={selected} compact />
            <GitCheckpoints repo={selected} compact />
          </>
        )}
      </div>
    );
  }

  return (
    <div className={`ws${selected ? " is-open" : repos.length || registering ? "" : " is-bare"}`}>
      <aside className="ws-rail">
        <header className="ws-rail-head">
          <div className="ws-rail-top"><h1 className="ws-rail-title">Repositories</h1></div>
          <button className={`neo-button${registering || selected ? "" : " primary"}`} type="button" onClick={() => setRegistering((value) => !value)}>
            {!registering && <Icon name="plus" />}
            {registering ? "Cancel" : "Add a code folder"}
          </button>
        </header>

        {registering && <div className="ws-filters">{registerForm}</div>}

        <div className="ws-list">
          {repos.length === 0 ? (
            <div className="ws-list-empty">
              <p>No code folders yet.</p>
            </div>
          ) : repos.map((repo) => (
            <button
              type="button"
              key={repo.id}
              className={`ws-row ${selected?.id === repo.id ? "active" : ""}`}
              onClick={() => setSelected(repo)}
            >
              <span className="ws-row-head">
                <span className="ws-row-title">{repo.name}</span>
              </span>
              <span className="ws-facts">
                <span>{whereItWorks(repo)}</span>
                <span>{filesIn(repo)}</span>
                <span>{formatBytes(repo.total_bytes)}</span>
              </span>
            </button>
          ))}
          {message && <div className="ws-notice">{message}</div>}
        </div>
      </aside>

      <section className="ws-main">{detail}</section>
    </div>
  );
}
