import { useCallback, useEffect, useMemo, useState } from "react";

import { ENDINGS } from "./AgentTurn.jsx";
import { api } from "./api.js";
import ArtifactsPanel from "./ArtifactsPanel.jsx";
import FileAttachments from "./FileAttachments.jsx";
import PatchApplications from "./PatchApplications.jsx";
import RelatedMemories from "./RelatedMemories.jsx";
import Icon from "./WorkspaceIcon.jsx";
import BackToList from "./BackToList.jsx";
import { keepDraft, keptDraft } from "./keptDrafts.js";
import "./workspace.css";

const STATUSES = { todo: "To do", doing: "Doing", blocked: "Blocked", done: "Done" };
const PRIORITIES = { low: "Low", medium: "Medium", high: "High", critical: "Critical" };
const RUNS = {
  queued: "Waiting its turn", running: "Working", waiting_approval: "Waiting for your answer", completed: "Finished",
  failed: "Did not work", stopped: "Stopped", cancelled: "Stopped", interrupted: "Cut off",
};
/** How a piece of work stands. Finished only when Neo says that it is: work that ran out of time is over too. */
export const standing = ({ status, stop_reason: reason }) => (status === "completed" && ENDINGS[reason]) || RUNS[status] || String(status).replaceAll("_", " ");
const count = (number, one, many) => `${number} ${number === 1 ? one : many}`;

const ONLY_A_DAY = /^\d{4}-\d{2}-\d{2}$/;
/** When it is due, in this computer's time. A day without a time lasts until that day is over. */
const moment = (value) => new Date(ONLY_A_DAY.test(value || "") ? `${value}T23:59` : value || "");

/** The same moment as the date field wants it: "2027-01-05T09:30", in this computer's time. */
export function forField(value) {
  const date = moment(value);
  if (Number.isNaN(date.getTime())) return "";
  const two = (number) => String(number).padStart(2, "0");
  return `${String(date.getFullYear()).padStart(4, "0")}-${two(date.getMonth() + 1)}-${two(date.getDate())}T${two(date.getHours())}:${two(date.getMinutes())}`;
}

function toDraft(task, projectId = "") {
  return {
    title: task?.title || "",
    description: task?.description || "",
    status: task?.status || "todo",
    priority: task?.priority || "medium",
    due_at: forField(task?.due_at),
    project_id: task?.project_id || (task ? "" : projectId),
    tags: (task?.tags || []).join(", "),
  };
}

function tagsFrom(value) {
  return value.split(",").map((tag) => tag.trim()).filter(Boolean);
}

function formatTime(value) {
  const date = moment(value);
  if (Number.isNaN(date.getTime())) return "";
  const year = date.getFullYear() === new Date().getFullYear() ? undefined : "numeric";
  const time = ONLY_A_DAY.test(value) ? {} : { hour: "numeric", minute: "2-digit" };
  return date.toLocaleString(undefined, { year, month: "short", day: "numeric", ...time });
}

/** "Due Jan 4, 9:00 AM", and a tone once that is past and the task is not done. */
export function due(task, now = Date.now()) {
  if (!task?.due_at) return null;
  const late = task.status !== "done" && moment(task.due_at).getTime() < now;
  return { text: `${late ? "Was due" : "Due"} ${formatTime(task.due_at)}`, tone: late ? "danger" : "" };
}

/**
 * The request that starts an agent run on a task.
 *
 * Text the user typed for this run is sent as the objective. When nothing was
 * typed, the run uses the task's own text -- but the browser asks the server to
 * load it rather than sending it back. A task's text is stored data with its own
 * provenance (one imported from a private GitHub issue is private), and once it is
 * just a string in a request the server cannot tell it from something typed.
 *
 * Exported because this choice is the whole of the security property here, and
 * the suite renders to static markup with no way to click the button.
 */
export function taskRunPayload(task, typedObjective, mode) {
  const typed = (typedObjective || "").trim();
  return {
    ...(typed ? { objective: typed } : { use_task_objective: true }),
    mode,
    task_id: task.id,
    project_id: task.project_id || null,
  };
}

export default function Tasks({ initialTaskId = null, initialProjectId = null, onOpenNote, onOpenFile, onTaskChange, onOpenAgentSession }) {
  const [tasks, setTasks] = useState([]);
  const [total, setTotal] = useState(0);
  const [loaded, setLoaded] = useState(false);
  const [projects, setProjects] = useState([]);
  const [notes, setNotes] = useState([]);
  const [taskTags, setTaskTags] = useState([]);
  const [selected, setSelected] = useState(null);
  const [isNew, setIsNew] = useState(false);
  const [draft, setDraft] = useState(toDraft(null));
  const [linkedNotes, setLinkedNotes] = useState([]);
  const [subtasks, setSubtasks] = useState([]);
  const [noteId, setNoteId] = useState("");
  const [tab, setTab] = useState("task");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [priority, setPriority] = useState("");
  const [projectId, setProjectId] = useState(initialProjectId || "");
  const [tag, setTag] = useState("");
  const [archived, setArchived] = useState(false);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [sessions, setSessions] = useState([]);
  const [mode, setMode] = useState("normal");
  const [objective, setObjective] = useState("");
  const [written, setWritten] = useState(0);

  const loadTasks = useCallback(async () => {
    const data = await api.tasksList({ q: query, status, priority, projectId, tag, includeArchived: archived });
    setTasks(data.tasks || []); setTotal(data.total || 0); setLoaded(true);
  }, [query, status, priority, projectId, tag, archived]);
  const loadChoices = useCallback(async () => {
    const [projectsData, notesData, tagsData] = await Promise.all([
      api.projectsList({ limit: 100 }), api.notesList({ limit: 100 }), api.tasksTags(),
    ]);
    setProjects(projectsData.projects || []); setNotes(notesData.notes || []); setTaskTags(tagsData.tags || []);
  }, []);

  useEffect(() => { loadTasks().catch((err) => setError(err.message)); }, [loadTasks]);
  useEffect(() => { loadChoices().catch((err) => setError(err.message)); }, [loadChoices]);
  useEffect(() => { if (initialTaskId && initialTaskId !== selected?.id) open(initialTaskId); }, [initialTaskId]);
  useEffect(() => { if (initialProjectId) setProjectId(initialProjectId); }, [initialProjectId]);

  const start = useMemo(() => toDraft(isNew ? null : selected, projectId), [isNew, selected, projectId]);
  const editing = isNew || Boolean(selected);
  const dirty = editing && JSON.stringify(draft) !== JSON.stringify(start);
  const filtered = Boolean(query || status || priority || tag || projectId || archived);
  const bare = loaded && tasks.length === 0 && !filtered && !editing;
  const free = notes.filter((note) => !linkedNotes.some((linked) => linked.id === note.id));
  const change = (field) => (event) => { const { value } = event.target; setDraft((now) => ({ ...now, [field]: value })); };
  const draftKey = isNew ? "task:new" : selected ? `task:${selected.id}` : null;
  useEffect(() => keepDraft(draftKey, dirty ? draft : null), [draftKey, dirty, draft]);
  const canLeave = () => {
    if (!dirty) return true;
    if (!window.confirm("Leave without saving your changes to this task?")) return false;
    keepDraft(draftKey, null);
    return true;
  };

  async function doing(what, work) {
    setBusy(what); setError(""); setNotice("");
    try { await work(); } catch (err) { setError(err.message || "That did not work."); } finally { setBusy(""); }
  }
  function show(task) {
    setSelected(task); setDraft(toDraft(task)); setIsNew(false);
  }
  function open(taskId) {
    if (!canLeave()) return undefined;
    return doing("open", async () => {
      const [data, runs] = await Promise.all([api.task(taskId), api.agentSessions({ taskId, limit: 20 })]);
      show(data.task); setDraft(keptDraft(`task:${taskId}`) ?? toDraft(data.task)); setLinkedNotes(data.notes || []); setSubtasks(data.subtasks || []); setSessions(runs.sessions || []);
      setNoteId(""); setObjective(""); onTaskChange?.(data.task.id);
    });
  }
  function startNew() {
    if (!canLeave()) return;
    setSelected(null); setIsNew(true); setDraft(keptDraft("task:new") ?? toDraft(null, projectId)); setTab("task");
    setLinkedNotes([]); setSubtasks([]); setSessions([]); setObjective(""); setError(""); setNotice("");
    onTaskChange?.(null);
  }
  function leave() {
    if (!canLeave()) return;
    setSelected(null); setIsNew(false); setDraft(toDraft(null)); setError(""); setNotice("");
    onTaskChange?.(null);
  }
  const save = () => doing("save", async () => {
    const said = {
      title: draft.title, description: draft.description, status: draft.status, priority: draft.priority,
      // Left alone, it stays exactly as it was: a day without a time does not get one.
      due_at: draft.due_at === forField(selected?.due_at) ? selected?.due_at || null : draft.due_at || null,
      project_id: draft.project_id || null, tags: tagsFrom(draft.tags),
    };
    const data = isNew ? await api.createTask(said) : await api.updateTask(selected.id, said);
    show(data.task); onTaskChange?.(data.task.id);
    await Promise.all([loadTasks(), loadChoices()]);
  });
  /** One change at once, which leaves alone what is written in the fields and not saved yet. */
  const now = (what, work) => doing(what, async () => {
    const { task } = await work();
    setSelected(task); setDraft((mine) => ({ ...mine, status: task.status }));
    await loadTasks();
  });
  const tick = () => now("tick", () => api.updateTask(selected.id, { status: selected.status === "done" ? "todo" : "done" }));
  function remove() {
    if (!window.confirm(`Delete “${selected.title}”?`)) return;
    doing("delete", async () => {
      await api.deleteTask(selected.id);
      keepDraft(draftKey, null);
      setSelected(null); setLinkedNotes([]); setSubtasks([]); setSessions([]); onTaskChange?.(null);
      await loadTasks();
    });
  }
  const addNote = () => doing("note", async () => {
    await api.attachNoteToTask(selected.id, noteId);
    setLinkedNotes((await api.task(selected.id)).notes || []); setNoteId("");
  });
  const dropNote = (id) => doing("note", async () => {
    await api.detachNoteFromTask(selected.id, id);
    setLinkedNotes((current) => current.filter((note) => note.id !== id));
  });
  const suggest = () => doing("suggest", async () => {
    const { files } = await api.filesList({ taskId: selected.id });
    if (!files?.length) throw new Error("Add a file on the Files tab first.");
    const { artifact } = await api.proposePatch({
      objective: (objective.trim() || [selected.title, selected.description].filter(Boolean).join("\n\n")).slice(0, 4000), task_id: selected.id,
      project_id: selected.project_id || null, file_ids: files.map((item) => item.id),
    });
    setWritten((value) => value + 1);
    setNotice(artifact.artifact_type === "patch_proposal"
      ? "The suggestion is below. Nothing has changed yet." : "No usable suggestion came of it. A larger model may do better.");
  });
  const work = () => doing("work", async () => {
    const { session } = await api.createAgentSession(taskRunPayload(selected, objective, mode));
    setObjective("");
    setSessions((await api.agentSessions({ taskId: selected.id, limit: 20 })).sessions || []);
    onOpenAgentSession?.(session.id);
  });

  const TABS = [["task", "Task"], ["notes", "Notes", linkedNotes.length], ["files", "Files"], ["neo", "Let Neo do it", sessions.length]];
  const create = (main) => (
    <button className={`neo-button${main ? " primary" : ""}`} type="button" onClick={startNew}><Icon name="plus" />New task</button>
  );

  return (
    <main className={`ws${editing ? " is-open" : tasks.length || filtered ? "" : " is-bare"}`}>
      <aside className="ws-rail">
        <header className="ws-rail-head">
          <div className="ws-rail-top"><h1 className="ws-rail-title">Tasks</h1></div>
          {bare || !loaded ? null : create(!editing)}
        </header>
        {bare ? null : (
          <div className="ws-filters">
            <div className="ws-search">
              <Icon name="search" />
              <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder="Search tasks" aria-label="Search tasks" />
              {query && <button className="ws-search-clear" type="button" onClick={() => setQuery("")} aria-label="Clear search"><Icon name="close" /></button>}
            </div>
            <div className="ws-filter-row">
              <select value={status} onChange={(event) => setStatus(event.target.value)} aria-label="Filter by status">
                <option value="">Any status</option>
                {Object.entries(STATUSES).map(([key, word]) => <option key={key} value={key}>{word}</option>)}
              </select>
              <select value={priority} onChange={(event) => setPriority(event.target.value)} aria-label="Filter by priority">
                <option value="">Any priority</option>
                {Object.entries(PRIORITIES).map(([key, word]) => <option key={key} value={key}>{word}</option>)}
              </select>
            </div>
            <div className="ws-filter-row">
              {projects.length > 0 && (
                <select value={projectId} onChange={(event) => setProjectId(event.target.value)} aria-label="Filter by project">
                  <option value="">Any project</option>
                  {projects.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}
                </select>
              )}
              {taskTags.length > 0 && (
                <select value={tag} onChange={(event) => setTag(event.target.value)} aria-label="Filter by tag">
                  <option value="">Any tag</option>
                  {taskTags.map((item) => <option key={item.tag} value={item.tag}>{item.tag} ({item.count})</option>)}
                </select>
              )}
              <button className="neo-button" type="button" aria-pressed={archived} onClick={() => setArchived((value) => !value)}>Show archived</button>
            </div>
          </div>
        )}

        {tasks.length ? <p className="ws-count">{count(total, "task", "tasks")}</p> : null}
        <div className="ws-list">
          {tasks.length === 0 ? (filtered && loaded ? (
            <div className="ws-list-empty">
              <p>No task matches.</p>
              <button className="ws-link" type="button" onClick={() => { setQuery(""); setStatus(""); setPriority(""); setTag(""); setProjectId(""); setArchived(false); }}>Clear filters</button>
            </div>
          ) : null) : tasks.map((task) => (
            <button key={task.id} type="button" className={`ws-row ${selected?.id === task.id ? "active" : ""}`} aria-current={selected?.id === task.id || undefined} onClick={() => open(task.id)}>
              <span className="ws-row-head">
                {task.pinned && <Icon name="pin" className="ws-row-pin" />}
                {task.status === "done" && <Icon name="check" className="ws-row-pin" />}
                <span className="ws-row-title">{task.title}</span>
              </span>
              {task.description && <span className="ws-row-excerpt">{task.description}</span>}
              <span className="ws-facts">
                <span className={task.status === "blocked" ? "warn" : ""}>{task.archived ? "Archived" : STATUSES[task.status] || task.status}</span>
                <span>{PRIORITIES[task.priority] || task.priority} priority</span>
                {due(task) && <span className={due(task).tone && "warn"}>{due(task).text}</span>}
                {task.subtask_count > 0 && <span>{task.open_subtask_count} of {count(task.subtask_count, "step", "steps")} open</span>}
                {task.project_title && <span>{task.project_title}</span>}
                {(task.tags || []).slice(0, 2).map((item) => <span key={item}>#{item}</span>)}
              </span>
            </button>
          ))}
        </div>
      </aside>

      <section className="ws-main">
        {!editing ? (
          <div className="ws-blank">
            {!loaded ? null : bare ? (
              <><h2>No tasks yet</h2><p>Write down what has to be done. Neo can start on it for you.</p>{create(true)}</>
            ) : <><h2>Choose a task</h2><p>Its notes and files open here, and Neo can start on it.</p></>}
            {error && <div className="ws-error" role="alert">{error}</div>}
          </div>
        ) : (
          <>
            <BackToList to="Tasks" onBack={leave} />
            <div className="ws-toolbar">
              <div className="ws-toolbar-state">
                {!isNew && tab !== "task" && <span className="ws-toolbar-title">{selected.title}</span>}
                <span role="status"><span className={`ws-dot${dirty ? " dirty" : ""}`} />{dirty ? "Not saved yet" : isNew ? "New" : "Saved"}</span>
                {!isNew && <span>{selected.completed_at && selected.status === "done" ? `Done ${formatTime(selected.completed_at)}` : `Changed ${formatTime(selected.updated_at)}`}</span>}
                {selected?.archived && <span>Archived</span>}
                {selected?.pinned && <span>Pinned</span>}
              </div>
              <div className="ws-toolbar-actions">
                {!isNew && (
                  <>
                    <button className="ws-action" type="button" onClick={tick} disabled={Boolean(busy)}><Icon name="check" />{selected.status === "done" ? "Not done yet" : "Done"}</button>
                    <button className="ws-action" type="button" onClick={() => now("pin", () => api.pinTask(selected.id, !selected.pinned))}><Icon name="pin" />{selected.pinned ? "Unpin" : "Pin"}</button>
                    <button className="ws-action" type="button" onClick={() => now("archive", () => api.archiveTask(selected.id, !selected.archived))}><Icon name="archive" />{selected.archived ? "Unarchive" : "Archive"}</button>
                    <button className="ws-action danger" type="button" onClick={remove}><Icon name="trash" />Delete</button>
                  </>
                )}
                <button className="neo-button primary" type="button" onClick={save} disabled={!dirty || !draft.title.trim() || Boolean(busy)}>Save</button>
              </div>
            </div>

            {!isNew && (
              <nav className="ws-tabs" aria-label="Task sections">
                {TABS.map(([key, label, number]) => (
                  <button key={key} type="button" className={`ws-tab ${tab === key ? "on" : ""}`} aria-pressed={tab === key} onClick={() => { setTab(key); setNotice(""); }}>
                    {label}{number ? <span className="ws-tab-count">{number}</span> : null}
                  </button>
                ))}
              </nav>
            )}

            <div className="ws-stage">
              <div className="ws-doc">
                {(isNew || tab === "task") && (
                  <>
                    <input
                      className="ws-title-input" value={draft.title} maxLength={200} onChange={change("title")} placeholder="What has to be done?" aria-label="Task title" autoFocus={isNew}
                      onKeyDown={(event) => { if (event.key === "Enter" && !event.nativeEvent.isComposing && dirty && draft.title.trim() && !busy) save(); }}
                    />
                    <div className="ws-field-row">
                      <label className="ws-field"><span>Status</span><select value={draft.status} onChange={change("status")}>{Object.entries(STATUSES).map(([key, word]) => <option key={key} value={key}>{word}</option>)}</select></label>
                      <label className="ws-field"><span>Priority</span><select value={draft.priority} onChange={change("priority")}>{Object.entries(PRIORITIES).map(([key, word]) => <option key={key} value={key}>{word}</option>)}</select></label>
                      <label className="ws-field"><span>Due</span><input type="datetime-local" value={draft.due_at} onChange={change("due_at")} /></label>
                      <label className="ws-field"><span>Project</span><select value={draft.project_id} onChange={change("project_id")}><option value="">No project</option>{projects.map((item) => <option key={item.id} value={item.id}>{item.title}</option>)}</select></label>
                      <label className="ws-field"><span>Tags</span><input value={draft.tags} onChange={change("tags")} placeholder="travel, family" /></label>
                    </div>
                    <textarea className="ws-textarea" value={draft.description} maxLength={50000} onChange={change("description")} placeholder="Anything that helps to get it done" aria-label="Description" />
                    {subtasks.length > 0 && (
                      <section className="ws-section">
                        <div className="ws-section-head"><h3 className="ws-section-title">Steps</h3></div>
                        <div className="ws-tiles">
                          {subtasks.map((step, index) => (
                            <button type="button" className="ws-tile" key={step.id} onClick={() => open(step.id)}>
                              <strong>{index + 1}. {step.title}</strong>
                              <span className={step.status === "blocked" ? "warn" : ""}>{STATUSES[step.status] || step.status}</span>
                            </button>
                          ))}
                        </div>
                      </section>
                    )}
                    {!isNew && <RelatedMemories scopeType="task" scopeId={selected.id} />}
                  </>
                )}

                {!isNew && tab === "notes" && (
                  <section className="ws-section">
                    <div className="ws-section-head"><h3 className="ws-section-title">Notes</h3></div>
                    {linkedNotes.length === 0 ? <p className="ws-empty-line">No notes with this task yet.</p> : (
                      <div className="ws-tiles">
                        {linkedNotes.map((note) => (
                          <div className="ws-tile" key={note.id}>
                            <strong>{note.title}</strong>
                            <span className="ws-tile-actions">
                              <button className="ws-action" type="button" onClick={() => onOpenNote?.(note.id)}>Open</button>
                              <button className="ws-action danger" type="button" onClick={() => dropNote(note.id)}>Take out</button>
                            </span>
                          </div>
                        ))}
                      </div>
                    )}
                    <div className="ws-attach">
                      <select value={noteId} onChange={(event) => setNoteId(event.target.value)} aria-label="Add a note">
                        <option value="">Choose a note to add</option>
                        {free.map((note) => <option key={note.id} value={note.id}>{note.title}</option>)}
                      </select>
                      <button className="neo-button" type="button" onClick={addNote} disabled={!noteId || Boolean(busy)}>Add</button>
                    </div>
                  </section>
                )}

                {!isNew && tab === "files" && <FileAttachments linkType="task" targetId={selected.id} onOpenFile={onOpenFile} />}

                {!isNew && tab === "neo" && (
                  <>
                    <section className="ws-section">
                      <div className="ws-section-head"><h3 className="ws-section-title">Let Neo do it</h3></div>
                      <p className="ws-help">Neo works from the title and the description of this task. If you write something here, it works from that instead.</p>
                      <textarea className="ws-textarea" value={objective} onChange={(event) => setObjective(event.target.value)} placeholder="For example: find the ferry times for Saturday, and book nothing" aria-label="What Neo should do instead" />
                      <div className="ws-find">
                        <select value={mode} onChange={(event) => setMode(event.target.value)} aria-label="Permission">
                          <option value="plan">Only make a plan</option>
                          <option value="normal">Ask first</option>
                          <option value="auto">Do it without asking</option>
                        </select>
                        <button className="neo-button primary" type="button" onClick={work} disabled={Boolean(busy)}><Icon name="play" />{busy === "work" ? "Starting…" : "Start"}</button>
                      </div>
                      {sessions.length > 0 && (
                        <div className="ws-tiles">
                          {sessions.map((session) => (
                            <button className="ws-tile" type="button" key={session.id} onClick={() => onOpenAgentSession?.(session.id)}>
                              <strong>{session.title}</strong>
                              <span className={session.status === "failed" ? "danger" : session.status === "waiting_approval" || (session.status === "completed" && ENDINGS[session.stop_reason]) ? "warn" : ""}>{standing(session)}</span>
                              <span>{formatTime(session.created_at)}</span>
                            </button>
                          ))}
                        </div>
                      )}
                    </section>
                    <section className="ws-section">
                      <div className="ws-section-head">
                        <h3 className="ws-section-title">Only a suggestion</h3>
                        <button className="neo-button" type="button" onClick={suggest} disabled={Boolean(busy)}>{busy === "suggest" ? "Writing it…" : "Suggest a change"}</button>
                      </div>
                      <p className="ws-help">Neo reads the files of this task and writes down what it would change, for you to look at. The files stay as they are.</p>
                    </section>
                    {notice && <div className="ws-notice" role="status">{notice}</div>}
                    <ArtifactsPanel taskId={selected.id} refreshKey={written} onApplied={() => setWritten((value) => value + 1)} />
                    <PatchApplications taskId={selected.id} refreshKey={written} />
                  </>
                )}
                {error && <div className="ws-error" role="alert">{error}</div>}
              </div>
            </div>
          </>
        )}
      </section>
    </main>
  );
}
