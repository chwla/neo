import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { askedFor, clock, keepValue, ruleWords, when } from "./computerChoices.js";

const KEEP = [
  ["chat", "As long as the chat"],
  ["30", "30 days"],
  ["7", "7 days"],
  ["1", "1 day"],
  ["0", "Only during the task"],
];

function SwitchRow({ id, title, children, checked, busy, onChange }) {
  return (
    <div className="stg-row">
      <div className="stg-row-text">
        <label htmlFor={id}>{title}</label>
        <p>{children}</p>
      </div>
      <div className="stg-row-control">
        <input id={id} className="stg-switch" type="checkbox" role="switch" checked={checked} disabled={busy}
          onChange={(event) => onChange(event.target.checked)} />
      </div>
    </div>
  );
}

function Group({ title, children }) {
  return (
    <section className="stg-group" aria-label={title}>
      <h4 className="stg-group-title">{title}</h4>
      {children}
    </section>
  );
}

/** Nothing for a while, whoever asks. */
export function PauseRow({ state, busy, onChoose }) {
  const until = state.paused_until;
  return (
    <div className="stg-row">
      <div className="stg-row-text">
        <strong>{until ? `Paused until ${clock(until)}` : "Take a break from it"}</strong>
        <p role="status">
          {until ? "Until then Neo uses none of your apps, not in a workflow either."
            : "Stops what Neo is doing in your apps and lets nothing new begin for an hour."}
        </p>
      </div>
      <div className="stg-row-control">
        <button type="button" className="neo-button" disabled={busy}
          onClick={() => onChoose({ pause_minutes: until ? 0 : 60 })}>
          {until ? "End the pause" : "Pause for an hour"}
        </button>
      </div>
    </div>
  );
}

/** Which AIs may see and use the apps. */
export function WhoMay({ state, busy, onChoose }) {
  return (
    <Group title="Which AI may use your apps">
      <div className="stg-row">
        <div className="stg-row-text">
          <strong>AIs on this computer</strong>
          <p>What your apps show stays here.</p>
        </div>
        <span className="computer-fixed">Always</span>
      </div>
      <SwitchRow id="computer-online" title="Online AIs" checked={state.online} busy={busy}
        onChange={(online) => onChoose({ online })}>
        What an app shows goes to the company behind the AI you chat with.
      </SwitchRow>
      {state.plans.map((plan) => (
        <SwitchRow key={plan.id} id={`computer-${plan.id}`} title={plan.name} checked={plan.allowed} busy={busy}
          onChange={(allowed) => onChoose({ plans: { [plan.id]: allowed } })}>
          What an app shows goes to {plan.maker}, on your own plan.
        </SwitchRow>
      ))}
    </Group>
  );
}

/** Rules for single apps and websites. Without one, Neo asks. */
export function Places({ state, busy, onRule }) {
  const [name, setName] = useState("");
  const [rule, setRule] = useState("never");
  const [apps, setApps] = useState([]);
  useEffect(() => {
    let over = false;
    api.computerApps().then((found) => { if (!over) setApps(found.apps ?? []); }).catch(() => {});
    return () => { over = true; };
  }, []);
  return (
    <Group title="Apps and websites">
      <p className="stg-note">
        Neo asks once in each task before it uses an app. Here you can close one to it for good, or let it in
        without a question. In a browser each website is asked for by itself. Sending, deleting and buying are asked for every time, whatever you choose.
      </p>
      {state.places.length ? (
        <ul className="computer-places">
          {state.places.map((place) => (
            <li key={`${place.kind} ${place.name}`}>
              <span>{place.name}</span>
              <select className="stg-select" aria-label={`Rule for ${place.name}`} value={place.rule} disabled={busy}
                onChange={(event) => onRule({ name: place.name, kind: place.kind, rule: event.target.value || null })}>
                <option value="never">{ruleWords("never")}</option>
                <option value="always">{ruleWords("always")}</option>
                <option value="">Ask me (remove from this list)</option>
              </select>
            </li>
          ))}
        </ul>
      ) : null}
      <form className="stg-inline-form" onSubmit={async (event) => {
        event.preventDefault();
        if (name.trim() && await onRule({ name: name.trim(), rule })) setName("");
      }}>
        <input value={name} list="computer-apps" placeholder="An app or a website" aria-label="App or website"
          autoComplete="off" onChange={(event) => setName(event.target.value)} />
        <datalist id="computer-apps">{apps.map((app) => <option key={app} value={app} />)}</datalist>
        <select className="stg-select" aria-label="Rule" value={rule} onChange={(event) => setRule(event.target.value)}>
          <option value="never">{ruleWords("never")}</option>
          <option value="always">{ruleWords("always")}</option>
        </select>
        <button type="submit" className="neo-button" disabled={busy || !name.trim()}>Add</button>
      </form>
    </Group>
  );
}

export function HowOften({ state, busy, onChoose }) {
  return (
    <Group title="How often Neo asks">
      <SwitchRow id="computer-each" title="Ask before every step" checked={state.each_step} busy={busy}
        onChange={(each_step) => onChoose({ each_step })}>
        Neo then stops before each click and each text, also in apps you always allow. Good for a first try;
        slower afterwards.
      </SwitchRow>
    </Group>
  );
}

/** Apps that draw their windows themselves: read the words in a picture, on this Mac. */
export function Unnamed({ state, busy, onChoose, onAsk }) {
  return (
    <Group title="Windows without names">
      <SwitchRow id="computer-words" title="Read the words in a window" checked={state.words} busy={busy}
        onChange={(words) => onChoose({ words })}>
        Some apps do not tell Neo what their buttons are called. Neo then takes a picture of that one window,
        reads the words in it on this Mac and throws the picture away at once. No AI gets the picture, only the
        words. Never done in a browser.
      </SwitchRow>
      {state.words && !state.pictures ? (
        <div className="stg-row">
          <div className="stg-row-text">
            <strong>Your Mac has to allow it too</strong>
            <p role="status">
              Press the button, choose Open System Settings, and switch on Neo Helper under Screen &amp; System
              Audio Recording. Neo records nothing: macOS has one switch for pictures and recordings.
            </p>
          </div>
          <div className="stg-row-control">
            <button type="button" className="neo-button primary" disabled={busy} onClick={onAsk}>Ask my Mac</button>
          </div>
        </div>
      ) : null}
    </Group>
  );
}

/** What Neo did, task by task, to look at and to delete. */
export function WhatWasDone({ state, busy, onChoose }) {
  const [tasks, setTasks] = useState(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState("");
  const [sure, setSure] = useState(false);
  const turn = useRef(0);

  const load = useCallback(async (before = "") => {
    const mine = ++turn.current;
    try {
      const found = await api.computerActivity(before);
      if (mine !== turn.current) return;
      setTasks((current) => (before ? [...(current ?? []), ...found.tasks] : found.tasks));
      setMore(found.more);
      setError("");
    } catch (caught) {
      if (mine === turn.current) setError(caught.message || String(caught));
    }
  }, []);
  useEffect(() => {
    load();
    return () => { turn.current += 1; };
  }, [load, state.keep_days]);

  async function remove(task) {
    setSure(false);
    try {
      await api.computerForget(task);
      await load();
    } catch (caught) {
      setError(caught.message || String(caught));
    }
  }

  return (
    <Group title="What Neo did in your apps">
      <div className="stg-row">
        <div className="stg-row-text">
          <label htmlFor="computer-keep">Keep the steps</label>
          <p>What an app showed and what Neo typed. Neo&apos;s answers stay in the chat either way.</p>
        </div>
        <div className="stg-row-control">
          <select id="computer-keep" className="stg-select" value={keepValue(state.keep_days)} disabled={busy}
            onChange={(event) => onChoose({ keep: event.target.value === "chat" ? "chat" : Number(event.target.value) })}>
            {KEEP.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </div>
      </div>
      {tasks?.length ? (
        <>
          <ul className="computer-done">
            {tasks.map((task) => (
              <li key={task.id}>
                <details>
                  <summary>
                    <span className="computer-asked">{askedFor(task)}</span>
                    <small>{when(task.began)} · {task.by} · {task.steps.length === 1 ? "1 step" : `${task.steps.length} steps`}</small>
                  </summary>
                  <ol>
                    {task.steps.map((step, index) => (
                      <li key={index} className={step.ok ? undefined : "is-not-done"}>
                        {step.what}{step.ok ? "" : " (not done)"}
                      </li>
                    ))}
                  </ol>
                  {task.over ? (
                    <button type="button" className="neo-button" onClick={() => remove(task.id)}>Delete these steps</button>
                  ) : <p className="stg-note">This task is still at work.</p>}
                </details>
              </li>
            ))}
          </ul>
          <div className="stg-actions">
            {more ? (
              <button type="button" className="neo-button" onClick={() => load(tasks[tasks.length - 1].began)}>Show more</button>
            ) : null}
            {sure ? (
              <>
                <button type="button" className="neo-button danger" onClick={() => remove("")}>Yes, delete all steps</button>
                <button type="button" className="neo-button" onClick={() => setSure(false)}>Keep them</button>
              </>
            ) : <button type="button" className="neo-button" onClick={() => setSure(true)}>Delete all</button>}
          </div>
        </>
      ) : <p className="stg-note" role="status">{tasks ? "Nothing yet." : error ? "" : "Looking"}</p>}
      {error ? <p className="neo-error" role="alert">{error}</p> : null}
      {state.plans.some((plan) => plan.allowed) ? (
        <p className="stg-note">Claude Code and Codex keep a record of their own, which Neo does not delete.</p>
      ) : null}
    </Group>
  );
}
