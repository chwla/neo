/**
 * Routines Neo can repeat: described in plain words, shown as steps, run by a click or
 * by the clock.
 *
 * What a run does happens in a conversation of its own; this page shows how far it is and
 * leads there. Nothing runs before the person has seen the steps.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { renderMarkdown } from "./markdown.js";
import {
  DAYS, EXAMPLES, KIND, KINDS, conversationGone, describeRun, describeSchedule, isLive, missing, stepState, timezone,
} from "./workflows.js";
import "./workflows.css";

const EMPTY = { name: "", steps: [{ kind: "ask", text: "" }], schedule: null };
let nextKey = 0;
/** Steps get a key of their own: moved or removed by place, a text field would keep the wrong words. */
const keyed = (steps) => steps.map((step) => ({ key: `s${(nextKey += 1)}`, ...step }));
const bare = (draft) => ({
  name: draft.name.trim(),
  steps: draft.steps.map(({ kind, text, repo_id: repo }) => ({ kind, text: text.trim(), repo_id: kind === "project" ? repo : null })),
  schedule: draft.schedule,
});

function StepEditor({ step, index, count, folders, computer, onChange, onMove, onRemove }) {
  const kind = KIND[step.kind];
  const name = `Step ${index + 1}`;
  return (
    <li className="wf-edit-step">
      <span className="wf-number" aria-hidden="true">{index + 1}</span>
      <div className="wf-edit-main">
        <div className="wf-edit-top">
          <select aria-label={`${name}: what kind`} value={step.kind} onChange={(event) => onChange({ kind: event.target.value })}>
            {KINDS.filter(({ id }) => id === step.kind || ({ project: folders.length, app: computer?.supported }[id] ?? true)).map(({ id, label }) => (
              <option key={id} value={id}>{label}</option>
            ))}
          </select>
          <span className="wf-edit-tools">
            <button type="button" aria-label={`Move step ${index + 1} up`} disabled={index === 0} onClick={() => onMove(-1)}>↑</button>
            <button type="button" aria-label={`Move step ${index + 1} down`} disabled={index === count - 1} onClick={() => onMove(1)}>↓</button>
            <button type="button" aria-label={`Remove step ${index + 1}`} disabled={count === 1} onClick={onRemove}>✕</button>
          </span>
        </div>
        <textarea
          aria-label={`${name}: what to do`}
          rows={step.kind === "note" || step.kind === "pause" ? 1 : 2}
          value={step.text}
          placeholder={kind.hint}
          maxLength={4000}
          onChange={(event) => onChange({ text: event.target.value })}
        />
        {step.kind === "app" && computer && !computer.enabled && (
          <small>{computer.reason || "Neo may not use this computer yet. Switch it on in Settings, under Your computer."}</small>
        )}
        {step.kind === "project" && (
          <select aria-label={`${name}: folder`} value={step.repo_id || ""} onChange={(event) => onChange({ repo_id: event.target.value || null })}>
            <option value="">Choose a folder</option>
            {folders.map((folder) => <option key={folder.id} value={folder.id}>{folder.name}</option>)}
          </select>
        )}
      </div>
    </li>
  );
}

function ScheduleEditor({ schedule, onChange }) {
  const toggle = (day) => onChange({
    ...schedule,
    days: schedule.days.includes(day) ? schedule.days.filter((item) => item !== day) : [...schedule.days, day].sort((a, b) => a - b),
  });
  return (
    <fieldset className="wf-when">
      <legend>When</legend>
      <label><input type="radio" name="wf-when" checked={!schedule} onChange={() => onChange(null)} /> When I start it</label>
      <label>
        <input
          type="radio" name="wf-when" checked={Boolean(schedule)}
          onChange={() => onChange({ days: [0, 1, 2, 3, 4], time: "08:00", timezone: timezone() })}
        /> By itself, on a schedule
      </label>
      {schedule && (
        <div className="wf-clock">
          <div className="wf-days" role="group" aria-label="Days">
            {DAYS.map((day, index) => (
              <button key={day} type="button" aria-label={day} aria-pressed={schedule.days.includes(index)} onClick={() => toggle(index)}>
                {day.slice(0, 2)}
              </button>
            ))}
          </div>
          <label>at <input type="time" value={schedule.time} onChange={(event) => onChange({ ...schedule, time: event.target.value })} /></label>
          <p>Neo has to be running on this computer. If it was closed at that time, the workflow runs once when you open Neo again.</p>
        </div>
      )}
    </fieldset>
  );
}

function Editor({ start, folders, computer, onSave, onCancel }) {
  const [draft, setDraft] = useState(() => ({ ...start, steps: keyed(start.steps) }));
  const [problem, setProblem] = useState("");
  const [saving, setSaving] = useState(false);
  const title = useRef(null);
  useEffect(() => { title.current?.focus(); }, []);
  const setSteps = (change) => setDraft((current) => ({ ...current, steps: change(current.steps) }));
  const move = (index, by) => setSteps((steps) => {
    const next = [...steps];
    [next[index], next[index + by]] = [next[index + by], next[index]];
    return next;
  });
  const save = async (run) => {
    const gap = missing(draft);
    if (gap) { setProblem(gap); return; }
    setSaving(true); setProblem("");
    try {
      await onSave(bare(draft), run);
    } catch (error) {
      setProblem(error.message);
      setSaving(false);
    }
  };
  return (
    <section className="wf-editor" aria-labelledby="wf-editor-title">
      <h2 id="wf-editor-title" ref={title} tabIndex={-1}>{start.id ? "Change this workflow" : "Check the steps"}</h2>
      {start.note && <p className="wf-note">{start.note}</p>}
      <label className="wf-name">Name <input value={draft.name} maxLength={80} onChange={(event) => setDraft({ ...draft, name: event.target.value })} /></label>
      <ol className="wf-edit-steps">
        {draft.steps.map((step, index) => (
          <StepEditor
            key={step.key} step={step} index={index} count={draft.steps.length} folders={folders} computer={computer}
            onChange={(change) => setSteps((steps) => steps.map((item) => (item.key === step.key ? { ...item, ...change } : item)))}
            onMove={(by) => move(index, by)}
            onRemove={() => setSteps((steps) => steps.filter((item) => item.key !== step.key))}
          />
        ))}
      </ol>
      <button type="button" className="wf-add" disabled={draft.steps.length >= 12} onClick={() => setSteps((steps) => [...steps, ...keyed([{ kind: "ask", text: "" }])])}>Add a step</button>
      <ScheduleEditor schedule={draft.schedule} onChange={(schedule) => setDraft({ ...draft, schedule })} />
      <p className="wf-problem" role="alert">{problem}</p>
      <div className="wf-buttons">
        <button type="button" className="neo-button primary" disabled={saving} onClick={() => save(true)}>Save and run now</button>
        <button type="button" className="neo-button" disabled={saving} onClick={() => save(false)}>Save</button>
        <button type="button" className="neo-button" disabled={saving} onClick={onCancel}>Cancel</button>
      </div>
    </section>
  );
}

function Answer({ text }) {
  // The same renderer as a chat's: it escapes whatever is not its own markup.
  return <div className="wf-answer chat-content" dangerouslySetInnerHTML={{ __html: renderMarkdown(text) }} />;
}

function RunView({ run, act, onOpenChat }) {
  const [busy, setBusy] = useState(false);
  // With what is on the screen: an OK is never taken for a later step, nor another try for an OK.
  const goOn = async () => {
    setBusy(true);
    await act(() => api.workflowContinue(run.id, run.step, run.status));
    setBusy(false);
  };
  return (
    <div className={`wf-run wf-run-${run.status}`}>
      <ol className="wf-track">
        {run.steps.map((step, index) => {
          const state = stepState(run, index);
          return (
            <li key={index} className={`wf-track-${state}`} aria-current={state === "now" ? "step" : undefined}>
              <i aria-hidden="true">{state === "done" ? "✓" : state === "failed" ? "!" : index + 1}</i>
              <span>{step.text || KIND[step.kind].label}</span>
            </li>
          );
        })}
      </ol>
      <p className="wf-run-says" role="status">{describeRun(run)}</p>
      {run.answer && run.status === "waiting" && <Answer text={run.answer} />}
      {run.answer && run.status === "done" && <details><summary>What Neo wrote</summary><Answer text={run.answer} /></details>}
      <div className="wf-buttons">
        {run.status === "waiting" && <button type="button" className="neo-button primary" disabled={busy} onClick={goOn}>OK, go on</button>}
        {(run.status === "failed" || run.status === "stopped") && !conversationGone(run) && <button type="button" className="neo-button primary" disabled={busy} onClick={goOn}>Try this step again</button>}
        {run.chat_id && <button type="button" className="neo-button" onClick={() => onOpenChat(run.chat_id)}>Open the conversation</button>}
        {isLive(run) && <button type="button" className="neo-button" onClick={() => act(() => api.workflowStop(run.id))}>Stop</button>}
      </div>
    </div>
  );
}

function Card({ workflow, act, onEdit, onOpenChat }) {
  const [asking, setAsking] = useState(false);
  const run = workflow.last_run;
  const live = isLive(run);
  return (
    <li className="wf-saved">
      <div className="wf-saved-top">
        <div>
          <h3>{workflow.name}</h3>
          <p>{describeSchedule(workflow.schedule)}, {workflow.steps.length === 1 ? "1 step" : `${workflow.steps.length} steps`}</p>
        </div>
        <div className="wf-buttons">
          {!live && <button type="button" className="neo-button" aria-label={`Run ${workflow.name}`} onClick={() => act(() => api.workflowRun(workflow.id, timezone()))}>Run</button>}
          <button type="button" className="neo-button" aria-label={`Change ${workflow.name}`} onClick={() => onEdit(workflow)}>Change</button>
          <button type="button" className="neo-button" aria-label={`Delete ${workflow.name}`} aria-expanded={asking} onClick={() => setAsking(!asking)}>Delete</button>
        </div>
      </div>
      {asking && (
        <div className="wf-ask" role="group" aria-label={`Delete ${workflow.name}?`}>
          <p>Delete this workflow? The conversations and notes it made stay.</p>
          <div className="wf-buttons">
            <button type="button" className="neo-button danger" onClick={() => act(() => api.workflowDelete(workflow.id))}>Delete</button>
            <button type="button" className="neo-button" onClick={() => setAsking(false)}>Keep it</button>
          </div>
        </div>
      )}
      {run && <RunView run={run} act={act} onOpenChat={onOpenChat} />}
    </li>
  );
}

export default function Workflows({ onOpenChat }) {
  const [workflows, setWorkflows] = useState(null);
  const [folders, setFolders] = useState([]);
  const [computer, setComputer] = useState(null);
  const [words, setWords] = useState("");
  const [thinking, setThinking] = useState(false);
  const [editing, setEditing] = useState(null);
  const [notice, setNotice] = useState("");
  const asked = useRef(0);
  const drafting = useRef(null);

  const load = useCallback(async () => {
    const mine = (asked.current += 1);
    try {
      const { workflows: list } = await api.workflows();
      // An older answer that arrives late must not undo a newer one.
      if (mine === asked.current) setWorkflows(list);
    } catch (error) {
      if (mine === asked.current) { setNotice(error.message); setWorkflows((current) => current || []); }
    }
  }, []);

  useEffect(() => {
    load();
    api.reposList({ limit: 50 }).then(({ repos }) => setFolders(repos || [])).catch(() => {});
    api.computer().then(setComputer).catch(() => {});
    return () => { asked.current += 1; drafting.current?.abort(); };
  }, [load]);

  const statuses = (workflows || []).map((workflow) => workflow.last_run?.status);
  const pace = statuses.includes("running") ? 1500 : statuses.includes("waiting") ? 6000 : 30000;
  useEffect(() => {
    const timer = window.setInterval(() => { if (!document.hidden) load(); }, pace);
    return () => window.clearInterval(timer);
  }, [load, pace]);

  const act = useCallback(async (change) => {
    setNotice("");
    try {
      await change();
    } catch (error) {
      setNotice(error.message);
    }
    await load();
  }, [load]);

  const describe = async (event) => {
    event.preventDefault();
    if (words.trim().length < 3 || thinking) return;
    const control = new AbortController();
    drafting.current = control;
    setThinking(true); setNotice("");
    try {
      const { workflow, understood, why } = await api.workflowDraft(words.trim(), timezone(), control.signal);
      setEditing({
        ...workflow,
        note: understood ? "" : `${why ? `No AI could work out the steps. ${why} For now it is one step.` : "Neo could not split this into steps, so it is one step for now."} You can change it and add more.`,
      });
    } catch (error) {
      if (error.name !== "AbortError") setNotice(error.message);
    } finally {
      if (drafting.current === control) { drafting.current = null; setThinking(false); }
    }
  };

  // Steps that are still being worked out must not take the place of what is changed here.
  const change = (workflow) => { drafting.current?.abort(); setEditing(workflow); };

  const save = async (draft, run) => {
    const saved = editing.id ? await api.workflowChange(editing.id, draft) : await api.workflowCreate(draft);
    setEditing(null); setWords("");
    await act(() => (run ? api.workflowRun(saved.id, timezone()) : Promise.resolve()));
  };

  return (
    <main className="ws-panel wf">
      <div className="wf-inner">
        <h1>Workflows</h1>
        <p className="wf-lead">Things Neo does for you again and again. Say what you want in your own words. Neo turns it into steps, and nothing runs until you have seen them.</p>
        <p className="wf-notice" role="status">{notice}</p>
        {editing ? (
          <Editor key={editing.id || "new"} start={editing} folders={folders} computer={computer} onSave={save} onCancel={() => setEditing(null)} />
        ) : (
          <>
            <form className="wf-describe" onSubmit={describe}>
              <label htmlFor="wf-words">What should Neo do?</label>
              <textarea
                id="wf-words" rows={3} value={words} maxLength={4000} disabled={thinking}
                placeholder="For example: every Monday morning, look up events near me this week and pick three I might like"
                onChange={(event) => setWords(event.target.value)}
                onKeyDown={(event) => { if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) describe(event); }}
              />
              <div className="wf-buttons">
                <button type="submit" className="neo-button primary" disabled={thinking || words.trim().length < 3}>{thinking ? "Working out the steps" : "Make the steps"}</button>
                {thinking
                  ? <button type="button" className="neo-button" onClick={() => drafting.current?.abort()}>Cancel</button>
                  : <button type="button" className="neo-button" onClick={() => setEditing(EMPTY)}>Build it myself</button>}
              </div>
              {!words && workflows?.length === 0 && (
                <div className="wf-examples" role="group" aria-label="Examples">
                  {EXAMPLES.map((example) => <button key={example} type="button" onClick={() => setWords(example)}>{example}</button>)}
                </div>
              )}
            </form>
            {workflows === null ? <p className="wf-quiet" role="status">Loading</p>
              : workflows.length > 0 && (
                <ul className="wf-list" aria-label="Your workflows">
                  {workflows.map((workflow) => <Card key={workflow.id} workflow={workflow} act={act} onEdit={change} onOpenChat={onOpenChat} />)}
                </ul>
              )}
          </>
        )}
      </div>
    </main>
  );
}
