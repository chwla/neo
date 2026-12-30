import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "./api.js";
import { waiting as underAnswers } from "./MemoryAsk.jsx";
import { decidedAboutMemory } from "./MemoryUse.jsx";
import MemoryChoices from "./MemoryChoices.jsx";
import { ROWS, dayInWords, dayOf, endOfDay, howItIs, inView, matches, momentOf, sorted, worded } from "./memoryList.js";
import { registerModal } from "./modalStack.js";
import { useDialogFocus } from "./dialogFocus.js";
import WorkspaceIcon from "./WorkspaceIcon.jsx";
import "./memory.css";

const SORT_OPTIONS = [["newest", "Newest first"], ["oldest", "Oldest first"], ["az", "A to Z"]];
const TOMORROW = () => dayOf(new Date(Date.now() + 86_400_000).toISOString());

/** Where a memory counts: everywhere, or in one project. */
function Where({ value, projects, onChange }) {
  return (
    <label>
      Used in
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Every chat</option>
        {projects.map((project) => (
          <option key={project.id} value={String(project.id)}>Only {project.name}</option>
        ))}
      </select>
    </label>
  );
}

function Category({ value, own, categories, onChange }) {
  return (
    <label>
      Category
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">{own ? `${own} (by Neo)` : "Let Neo choose"}</option>
        {categories.map((one) => <option key={one.key} value={one.key}>{one.name}</option>)}
      </select>
    </label>
  );
}

function Check({ checked, onChange, children }) {
  return (
    <label className="memory-check">
      <input type="checkbox" checked={checked} onChange={(event) => onChange(event.target.checked)} />
      <span>{children}</span>
    </label>
  );
}

/** What Neo knew before, for a memory that was corrected. */
function Earlier({ id }) {
  const [entries, setEntries] = useState([]);
  useEffect(() => {
    let here = true;
    api.memoryHistory(id).then((found) => here && setEntries(found), () => {});
    return () => { here = false; };
  }, [id]);
  if (!entries.length) return null;
  return (
    <details className="memory-earlier">
      <summary>Before that</summary>
      <ul>{entries.map((entry, at) => <li key={at}>{entry.text} <small>until {dayInWords(entry.until)}</small></li>)}</ul>
    </details>
  );
}

function Editor({ record, categories, projects, run, onClose }) {
  const [text, setText] = useState(record.display_text || "");
  const [category, setCategory] = useState(record.category_chosen ? record.category : "");
  const [project, setProject] = useState(record.scope?.project_id || "");
  const [pinned, setPinned] = useState(Boolean(record.pinned));
  const [hereOnly, setHereOnly] = useState(Boolean(record.here_only));
  const [until, setUntil] = useState(dayOf(record.until));
  const [saving, setSaving] = useState(false);
  const nameOf = (key) => categories.find((one) => one.key === key)?.name;

  // Only what was changed is sent, so the text of a memory that was only moved stays its own.
  function changes() {
    const said = text.trim();
    return {
      ...(said !== record.display_text && { value: said, display_text: said }),
      ...(category !== (record.category_chosen ? record.category : "") && { category: category || null }),
      ...(project !== (record.scope?.project_id || "") && { project_id: project || null }),
      ...(pinned !== Boolean(record.pinned) && { pinned }),
      ...(hereOnly !== Boolean(record.here_only) && { here_only: hereOnly }),
      ...(until !== dayOf(record.until) && { until: endOfDay(until) }),
    };
  }

  async function act(work) {
    setSaving(true);
    const done = await run(work);
    setSaving(false);
    if (done) onClose();
  }

  function save(event) {
    event.preventDefault();
    const changed = changes();
    if (!Object.keys(changed).length) onClose();
    else act(() => api.updateMemory(record.id, { ...changed, expected_revision: record.revision }));
  }

  return (
    <form className="memory-form" onSubmit={save}>
      <label>
        Memory
        <textarea value={text} autoFocus rows={2} onChange={(event) => setText(event.target.value)} />
      </label>
      <div className="memory-pair">
        <Category value={category} own={!record.category_chosen && nameOf(record.category)} categories={categories} onChange={setCategory} />
        <Where value={project} projects={projects} onChange={setProject} />
        <label>
          Used until
          <input type="date" value={until} min={until && until === dayOf(record.until) ? undefined : TOMORROW()} onChange={(event) => setUntil(event.target.value)} />
        </label>
      </div>
      <Check checked={pinned} onChange={setPinned}>Always keep this in mind, also when a question does not seem to need it</Check>
      {record.private
        ? <p className="memory-private">This one is private (health, an address or a number), so it never leaves this computer. Only an AI that runs here gets it, when it fits your question.</p>
        : <Check checked={hereOnly} onChange={setHereOnly}>Keep on this computer: Neo gives it to no online AI or coding app. What is said about it in a chat is part of that chat</Check>}
      <Earlier id={record.id} />
      <div className="dialog-actions">
        <button className="neo-button primary" type="submit" disabled={saving || !text.trim()}>{saving ? "Saving" : "Save"}</button>
        <button className="neo-button" type="button" disabled={saving} onClick={onClose}>Cancel</button>
        <button className="neo-button danger memory-last" type="button" disabled={saving} onClick={() => act(() => api.deleteMemory(record.id))}>Forget it</button>
      </div>
    </form>
  );
}

function NewMemory({ view, categories, projects, run, onClose }) {
  const [kind, id] = [view.slice(0, view.indexOf(":")), view.slice(view.indexOf(":") + 1)];
  const [text, setText] = useState("");
  // It starts where the person is looking, so it shows up there.
  const [category, setCategory] = useState(kind === "category" ? id : "");
  const [project, setProject] = useState(kind === "project" ? id : "");
  const [saving, setSaving] = useState(false);

  async function save(event) {
    event.preventDefault();
    const said = text.trim();
    setSaving(true);
    // All in one: it is never kept without what was chosen for it.
    const done = await run(() => api.createMemory({
      value: said,
      display_text: said,
      scope_type: project ? "project" : "global",
      project_id: project || null,
      category: category || null,
      pinned: view === "pinned",
      here_only: view === "here",
    }));
    setSaving(false);
    if (done) onClose();
  }

  return (
    <form className="memory-form memory-new" onSubmit={save}>
      <label>
        What should Neo remember?
        <textarea value={text} autoFocus rows={2} onChange={(event) => setText(event.target.value)} />
      </label>
      <div className="memory-pair">
        <Category value={category} categories={categories} onChange={setCategory} />
        <Where value={project} projects={projects} onChange={setProject} />
      </div>
      <div className="dialog-actions">
        <button className="neo-button primary" type="submit" disabled={saving || !text.trim()}>{saving ? "Saving" : "Save"}</button>
        <button className="neo-button" type="button" disabled={saving} onClick={onClose}>Cancel</button>
      </div>
    </form>
  );
}

/** What Neo would like to keep and has not, because the person wants to be asked. */
function Waiting({ entries, run }) {
  if (!entries.length) return null;
  return (
    <section className="memory-waiting" aria-label="Waiting for your yes">
      <h3>May Neo remember this?</h3>
      {entries.map((entry) => (
        <div key={entry.id} className="memory-request">
          <p>{worded(entry)}</p>
          <button className="neo-button" type="button" aria-label={`Yes, remember: ${worded(entry)}`} onClick={() => run(() => api.acceptMemoryCandidate(entry.id, { expected_revision: entry.revision }))}>Yes</button>
          <button className="neo-button" type="button" aria-label={`No, leave out: ${worded(entry)}`} onClick={() => run(() => api.rejectMemoryCandidate(entry.id, { expected_revision: entry.revision }))}>No</button>
        </div>
      ))}
    </section>
  );
}

function OwnCategory({ category, count, run, onRemoved }) {
  const [name, setName] = useState(null);
  return (
    <div className="memory-own">
      {name === null ? (
        <>
          <button type="button" className="memory-quiet" onClick={() => setName(category.name)}>Rename</button>
          <button
            type="button"
            className="memory-quiet"
            title={count ? "Its memories stay. Neo sorts them again." : undefined}
            onClick={async () => { if (await run(() => api.deleteMemoryCategory(category.key))) onRemoved(); }}
          >
            Remove category
          </button>
        </>
      ) : (
        <form onSubmit={async (event) => { event.preventDefault(); if (await run(() => api.updateMemoryCategory(category.key, { name }))) setName(null); }}>
          <input aria-label="Name of the category" value={name} autoFocus maxLength={40} onChange={(event) => setName(event.target.value)} />
          <button className="neo-button" type="submit" disabled={!name.trim()}>Save</button>
        </form>
      )}
    </div>
  );
}

/** The list on the left: everything, then each category and each project that has memories. */
function Index({ view, choose, records, categories, projects, run }) {
  const [naming, setNaming] = useState(null);
  const count = (key) => records.filter((record) => inView(record, key)).length;
  const inProjects = projects
    .map((project) => ({ key: `project:${project.id}`, name: project.name }))
    .filter((entry) => count(entry.key) || entry.key === view);
  const entry = ({ key, name }) => {
    const held = count(key);
    return (
      <button key={key} type="button" className={`memory-place${held ? "" : " is-empty"}`} aria-current={view === key ? "true" : undefined} onClick={() => choose(key)}>
        <span>{name}</span>{held > 0 && <small>{held}</small>}
      </button>
    );
  };
  return (
    <nav className="memory-index" aria-label="Parts of memory">
      {entry({ key: "all", name: "Everything" })}
      {(count("pinned") > 0 || view === "pinned") && entry({ key: "pinned", name: "Always in mind" })}
      {(count("here") > 0 || view === "here") && entry({ key: "here", name: "Kept on this computer" })}
      <h3>Categories</h3>
      {categories.map((one) => entry({ key: `category:${one.key}`, name: one.name }))}
      {naming === null ? (
        <button type="button" className="memory-place is-new" onClick={() => setNaming("")}><WorkspaceIcon name="plus" /><span>New category</span></button>
      ) : (
        <form
          onSubmit={async (event) => {
            event.preventDefault();
            let made = null;
            if (await run(async () => { made = await api.createMemoryCategory({ name: naming }); })) {
              setNaming(null);
              choose(`category:${made.key}`);
            }
          }}
        >
          <input
            aria-label="Name of the new category"
            placeholder="Name, then Enter"
            value={naming}
            autoFocus
            maxLength={40}
            onChange={(event) => setNaming(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Escape") { event.stopPropagation(); setNaming(null); } }}
            onBlur={() => { if (!naming.trim()) setNaming(null); }}
          />
        </form>
      )}
      {inProjects.length > 0 && <h3>Only in one project</h3>}
      {inProjects.map(entry)}
    </nav>
  );
}

function facts(record, { view, categories }) {
  const place = categories.find((one) => one.key === record.category)?.name;
  const learned = (record.learned_in || []).map((entry) => entry.project_name);
  return [
    record.pinned && view !== "pinned" && "Always in mind",
    place && !view.startsWith("category:") && place,
    record.scope?.type === "project" && `Only in ${record.scope.project_name}`,
    record.scope?.type !== "project" && learned.length > 0 && `Learned in ${learned.join(", ")}`,
    record.here_only && view !== "here" && "Kept on this computer",
    record.until && (momentOf(record.until) < Date.now()
      ? `Not used since ${dayInWords(record.until)}` : `Used until ${dayInWords(record.until)}`),
  ].filter(Boolean);
}

const NONE = [];

/** ``only``: the memories of one answer, shown first when it was opened from there. */
export default function MemoryDialog({ onClose, only = NONE }) {
  const [records, setRecords] = useState([]);
  const [waiting, setWaiting] = useState([]);
  const [categories, setCategories] = useState([]);
  const [projects, setProjects] = useState([]);
  const [choices, setChoices] = useState(null);
  const [view, setView] = useState(only.length ? "answer" : "all");
  const [side, setSide] = useState("list"); // or "choices"
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState(null);
  const [picked, setPicked] = useState(null); // a Set while several are being chosen
  const [sure, setSure] = useState(false); // asked whether the chosen ones may go
  const [looked, setLooked] = useState("");
  const [order, setOrder] = useState("newest");
  const [shown, setShown] = useState(ROWS);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  // On the modal stack like every other dialog: Escape closes it, and keyboard shortcuts wait
  // until it is gone.
  const closeRef = useRef(onClose);
  closeRef.current = onClose;
  useEffect(() => registerModal(() => closeRef.current?.()), []);
  const dialogRef = useDialogFocus();

  const refresh = useCallback(async () => {
    const [kept, asked, places, chatProjects, decided] = await Promise.all([
      api.memory(), api.memoryCandidates(), api.memoryCategories(), api.chatProjects(), api.memoryChoices(),
    ]);
    setRecords(kept);
    setWaiting(asked);
    underAnswers.now(asked);
    setCategories(places);
    setProjects(chatProjects);
    setChoices(decided);
    decidedAboutMemory(decided);
  }, []);

  /** Do something, then show how things are now. Whether it worked is the answer. */
  const run = useCallback(async (work) => {
    setError("");
    try {
      await work();
      await refresh();
      return true;
    } catch (caught) {
      setError(caught.message || String(caught));
      return false;
    }
  }, [refresh]);

  useEffect(() => { run(async () => {}).finally(() => setLoading(false)); }, [run]);

  const found = useMemo(
    () => sorted(records.filter((record) => inView(record, view, only) && matches(record, looked)), order),
    [looked, only, order, records, view],
  );
  const category = view.startsWith("category:") ? categories.find((one) => `category:${one.key}` === view) : null;
  const title = category?.name
    || projects.find((project) => `project:${project.id}` === view)?.name
    || { answer: "With that answer", pinned: "Always in mind", here: "Kept on this computer" }[view] || "Everything";

  function choose(next) {
    setView(next);
    setSide("list");
    setAdding(false);
    setOpen(null);
    setPicked(null);
    setShown(ROWS);
  }

  function pick(id) {
    setSure(false);
    setPicked((chosen) => {
      const next = new Set(chosen);
      if (!next.delete(id)) next.add(id);
      return next;
    });
  }

  const chosen = picked ? found.filter((record) => picked.has(record.id)) : [];
  const withChosen = async (work) => {
    setSure(false);
    if (await run(work)) setPicked(null);
  };

  return (
    <div className="modal-backdrop" role="presentation" onMouseDown={onClose}>
      <section
        ref={dialogRef}
        tabIndex={-1}
        className="neo-dialog memory-dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby="memory-dialog-title"
        onMouseDown={(event) => event.stopPropagation()}
      >
        <div className="dialog-title-row">
          <h2 id="memory-dialog-title">Memory</h2>
          <button className="dialog-close" type="button" aria-label="Close" onClick={onClose}><WorkspaceIcon name="close" /></button>
        </div>
        <p className="memory-lead">
          <span role="status">{howItIs(choices)}</span>{" "}
          <button type="button" className="memory-quiet" aria-pressed={side === "choices"} onClick={() => setSide(side === "choices" ? "list" : "choices")}>
            {side === "choices" ? "Back to the memories" : "Change how it works"}
          </button>
        </p>
        {error && <div className="neo-error" role="alert">{error}</div>}
        <div className="memory-sides">
          <Index view={side === "list" ? view : ""} choose={choose} records={records} categories={categories} projects={projects} run={run} />
          {side === "choices" ? (
            <div className="memory-scroll">
              <MemoryChoices
                choices={choices}
                choose={(change) => run(() => api.chooseMemory(change))}
                count={records.length}
                waiting={waiting.length}
                refresh={refresh}
                reportError={setError}
              />
            </div>
          ) : (
            <div className="memory-list">
              <div className="memory-bar">
                <h3>{title}</h3>
                {category?.own && <OwnCategory key={category.key} category={category} count={found.length} run={run} onRemoved={() => choose("all")} />}
                <button className={`neo-button${adding || open ? "" : " primary"}`} type="button" aria-expanded={adding} onClick={() => { setAdding((now) => !now); setOpen(null); }}>
                  <WorkspaceIcon name="plus" />Add a memory
                </button>
              </div>
              {(records.length > 6 || looked) && (
                <div className="memory-find">
                  <input type="search" aria-label="Find a memory" placeholder="Find" value={looked} onChange={(event) => { setLooked(event.target.value); setShown(ROWS); }} />
                  <select value={order} aria-label="Order" onChange={(event) => setOrder(event.target.value)}>
                    {SORT_OPTIONS.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
                  </select>
                  <button type="button" className="memory-quiet" aria-pressed={picked !== null} onClick={() => { setPicked(picked ? null : new Set()); setSure(false); setOpen(null); }}>
                    {picked ? "Done" : "Choose several"}
                  </button>
                </div>
              )}
              {picked && (
                <div className="memory-chosen" role="group" aria-label="With the chosen memories">
                  <button type="button" className="memory-quiet" onClick={() => { setSure(false); setPicked(new Set(chosen.length === found.length ? [] : found.map((record) => record.id))); }}>
                    {chosen.length === found.length && found.length ? "None" : "All"}
                  </button>
                  <span role="status">{chosen.length} chosen</span>
                  <select
                    value=""
                    aria-label="Move the chosen memories to"
                    disabled={!chosen.length}
                    onChange={(event) => {
                      const to = event.target.value;
                      withChosen(async () => { for (const record of chosen) await api.updateMemory(record.id, { category: to }); });
                    }}
                  >
                    <option value="" disabled>Move to</option>
                    {categories.map((one) => <option key={one.key} value={one.key}>{one.name}</option>)}
                  </select>
                  <button
                    type="button"
                    className="neo-button danger"
                    disabled={!chosen.length}
                    onClick={() => (sure ? withChosen(async () => {
                      for (let at = 0; at < chosen.length; at += 100) {
                        await api.forgetMemories({ ids: chosen.slice(at, at + 100).map((record) => record.id) });
                      }
                    }) : setSure(true))}
                  >
                    {sure ? `Forget ${chosen.length} for good` : `Forget ${chosen.length > 1 ? "them" : "it"}`}
                  </button>
                  {sure && <button type="button" className="neo-button" onClick={() => setSure(false)}>Keep</button>}
                </div>
              )}
              <div className="memory-scroll">
                {adding && <NewMemory key={view} view={view} categories={categories} projects={projects} run={run} onClose={() => setAdding(false)} />}
                {view === "all" && !looked && <Waiting entries={waiting} run={run} />}
                {found.slice(0, shown).map((record) => (
                  <section key={record.id} className="memory-record" data-memory-id={record.id}>
                    {picked && <input type="checkbox" aria-label={worded(record)} checked={picked.has(record.id)} onChange={() => pick(record.id)} />}
                    <div className="memory-record-main">
                      <p>{worded(record)}</p>
                      <p className="memory-facts">{facts(record, { view, categories }).map((fact) => <span key={fact}>{fact}</span>)}</p>
                    </div>
                    {!picked && (
                      <button
                        className="memory-quiet"
                        type="button"
                        aria-expanded={open === record.id}
                        aria-label={`Change: ${worded(record)}`}
                        onClick={() => { setOpen(open === record.id ? null : record.id); setAdding(false); }}
                      >
                        Change
                      </button>
                    )}
                    {open === record.id && <Editor record={record} categories={categories} projects={projects} run={run} onClose={() => setOpen(null)} />}
                  </section>
                ))}
                {found.length > shown && (
                  <button type="button" className="neo-button memory-more" onClick={() => setShown(shown + ROWS)}>Show {Math.min(ROWS, found.length - shown)} more</button>
                )}
                {loading ? <p className="memory-empty" role="status">Loading</p> : !found.length && !adding && !error && (
                  <div className="memory-empty">
                    <strong>{looked ? "Nothing found" : "Nothing here yet"}</strong>
                    <p>
                      {looked ? "Try fewer or other words."
                        : category?.about ? `This is for: ${category.about.charAt(0).toLowerCase()}${category.about.slice(1)}. Tell Neo in a chat, or add it here.`
                          : "Tell Neo something in a chat, for example “Remember that my sister's wedding is on 12 March.” Or add it here."}
                    </p>
                  </div>
                )}
              </div>
            </div>
          )}
        </div>
      </section>
    </div>
  );
}
