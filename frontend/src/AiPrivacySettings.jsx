/**
 * Settings, AI and privacy: what each AI feature uses, whether it may ever fall back on a
 * cloud model, and what can leave this computer.
 *
 * Every switch starts off. Turning one on asks first, and allows one exact provider, address
 * and model; the server drops the permission when any of them changes.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { Modal } from "./App.jsx";
import { api } from "./api.js";
import { modelTitle } from "./chatPresentation.js";
import { Destination } from "./localAiParts.jsx";
import { placed } from "./localAi.js";
import "./localAi.css";

const STATE = { ready: "Ready", limited: "Limited", unavailable: "Not working" };

function AllowDialog({ row, models, busy, error, onAllow, onClose }) {
  const [chosen, setChosen] = useState(
    () => models.find((model) => model.model_id === row.model_id) || models[0],
  );
  return (
    <Modal title={`Let ${row.name} use a cloud model?`} onClose={onClose} className="la-dialog">
      {models.length > 1 ? (
        <label className="la-path">
          <span>Which one</span>
          <select value={chosen.model_id} onChange={(event) => setChosen(models.find((model) => model.model_id === event.target.value))}>
            {models.map((model) => <option key={model.model_id} value={model.model_id}>{model.model} ({model.provider})</option>)}
          </select>
        </label>
      ) : <p>{chosen.model}</p>}
      <p>{placed("Only when the model on this computer fails, ")}Neo would send this to <Destination to={chosen} />:</p>
      <ul className="la-effects">
        {row.route === "vision" ? <li>the picture to describe</li> : (
          <>
            <li>your request and the conversation or work so far</li>
            <li>text from attached or open files, and pictures</li>
            {row.route === "agent" ? <li>what Neo read in your apps for this task. It asks before it reads one</li> : null}
            <li>memories Neo adds to help answer, if you let online models see them</li>
          </>
        )}
      </ul>
      <p>Neo marks those answers &quot;Answered by a cloud model&quot;. {placed("Searching your memories stays on this computer.")}</p>
      {chosen.key_missing ? <p>Its key is not set yet, so it would not work until you add it.</p> : null}
      {error ? <div className="neo-error" role="alert">{error}</div> : null}
      <div className="dialog-actions">
        <button type="button" onClick={onClose}>Keep it off</button>
        <button type="button" className="la-go" disabled={busy} onClick={() => onAllow(chosen)}>Allow</button>
      </div>
    </Modal>
  );
}

function Feature({ row, onChange }) {
  const where = row.on_this_computer ? placed("on this computer") : `sent to ${row.provider}`;
  return (
    <li className={`la-step la-ready-${row.state}`}>
      <span className="la-step-name">{row.name === "Agent Mode" ? "Tasks" : row.name}
        <small>{row.model ? `${modelTitle(row.model)}, ${where}` : "No model"}</small>
      </span>
      <span className="la-step-state">{STATE[row.state]}
        {row.why ? <small>{placed(row.why)}{row.fix ? <> <button type="button" className="la-link" onClick={onChange}>{row.fix.replace(/\.$/, "")}</button></> : null}</small> : null}
      </span>
    </li>
  );
}

export default function AiPrivacySettings({ onSectionChange, onOpenPage }) {
  const [view, setView] = useState(null);
  const [error, setError] = useState("");
  const [asking, setAsking] = useState(null);
  const [busy, setBusy] = useState(false);
  const latest = useRef(0);

  const load = useCallback(async () => {
    const ticket = ++latest.current;
    try {
      const next = await api.llmPrivacy();
      if (ticket === latest.current) setView(next);
    } catch (caught) {
      if (ticket === latest.current) setError(caught.message);
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  async function set(row, allow, model) {
    setBusy(true);
    setError("");
    try {
      await api.setCloudFallback(row.route, allow, model);
      setAsking(null);
    } catch (caught) {
      setError(caught.message);
    }
    await load();
    setBusy(false);
  }

  if (!view) return error ? <div className="neo-error" role="alert">{error}</div> : <p role="status" className="la-checking">Checking…</p>;
  const { features, fallbacks, cloud_models: cloud, leaves } = view;
  const go = (place) => (place === "models" || place === "memory" ? onOpenPage(place) : onSectionChange(place));

  return (
    <div className="la la-settings">
      <section aria-label="What each feature uses">
        <h4 className="stg-group-title">What each feature uses</h4>
        <ul className="la-steps">
          {features.map((row) => <Feature key={row.feature} row={row} onChange={() => onOpenPage("localModels")} />)}
        </ul>
      </section>

      <section aria-label="If a model fails">
        <h4 className="stg-group-title">{placed("If a model on this computer fails")}</h4>
        <p className="la-small">Neo tells you and stops. It never uses a cloud model instead, unless you allow it here.
          {cloud.length ? "" : " There is no cloud model set up, so there is nothing to allow."}</p>
        {error && !asking ? <div className="neo-error" role="alert">{error}</div> : null}
        {fallbacks.map((row) => {
          const off = !row.allowed && (!cloud.length || !row.here);
          return (
            <div className="stg-row" key={row.route}>
              <div className="stg-row-text">
                <label htmlFor={`cloud-${row.route}`}>{row.name} may use a cloud model</label>
                {row.allowed ? <p>Allowed: {row.model} ({row.provider})</p>
                  : cloud.length && !row.here ? <p>{placed("It does not use a model on this computer now.")}</p> : null}
              </div>
              <div className="stg-row-control">
                <input id={`cloud-${row.route}`} className="stg-switch" type="checkbox" role="switch"
                  checked={row.allowed} disabled={busy || off}
                  onChange={(event) => {
                    setError("");
                    if (event.target.checked) setAsking(row);
                    else set(row, false);
                  }} />
              </div>
            </div>
          );
        })}
      </section>

      <section aria-label="What can leave this computer">
        <h4 className="stg-group-title">{placed("What can leave this computer")}</h4>
        <dl className="la-leaves">
          {leaves.map((row) => (
            <div key={row.id}>
              <dt>{row.name}</dt>
              <dd>{placed(row.text)}{row.change ? <> <button type="button" className="la-link" aria-label={`Change ${row.name}`} onClick={() => go(row.change)}>Change</button></> : null}</dd>
            </div>
          ))}
        </dl>
        <p className="la-small">{placed("Chats, memories, notes and files are stored on this computer.")}</p>
      </section>

      {asking ? (
        <AllowDialog row={asking} models={cloud} busy={busy} error={error}
          onClose={() => { setAsking(null); setError(""); }} onAllow={(model) => set(asking, true, model)} />
      ) : null}
    </div>
  );
}
