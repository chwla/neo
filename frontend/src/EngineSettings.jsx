/**
 * Settings, Advanced, Built-in engine: the software that runs models on this computer.
 *
 * Everything here belongs to the computer and not to one profile. Neo decides where models
 * run and how long they stay loaded unless someone chooses otherwise; a setting in the
 * environment wins over both, and the page says so.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { SpeedCheck } from "./localAiParts.jsx";
import { placed, size } from "./localAi.js";
import "./localAi.css";

const LOOK_EVERY_MS = 4000;
const PLACE = { gpu: "graphics", cpu: "processor" };
const KEEP = { "5m": "5 minutes", "30m": "30 minutes", "2h": "2 hours", "-1": "Until Neo closes" };
const STAGE = {
  downloading: "Downloading", copying: "Copying", verifying: "Checking it",
  extracting: "Unpacking", checking: "Trying it", activating: "Almost done",
};

export function versionText({ enabled, installed, install }) {
  if (install?.state === "running") return `${STAGE[install.stage] || "Installing"}…`;
  if (!installed) return enabled ? "Not installed" : "Turned off";
  if (!installed.install_id) return "A developer's own copy, not checked by Neo";
  return installed.verified
    ? `llama.cpp ${installed.build}, checked`
    : "Its files changed since they were installed, so Neo will not run it";
}

export function eventText({ event, name, reason }) {
  if (event === "load") return `${name} was loaded`;
  if (event === "grow") return `${name} was loaded again, with room for a longer conversation`;
  if (event === "evict") {
    return `${name} was unloaded${reason.startsWith("made room") ? " to make room for another model" : `: ${reason}`}`;
  }
  if (event === "step_down") return `${name} uses smaller settings for a while: ${reason}`;
  if (event === "load_failed") return `${name} could not be loaded`;
  if (event === "crash") return `${name} stopped unexpectedly`;
  return `${name}: ${event}`;
}

/** A setting Neo decides unless someone chooses; locked while the environment sets it. */
function Choice({ id, label, option, auto, choices, busy, note, onChange }) {
  const set = option.set_by;
  return (
    <div>
      <dt><label htmlFor={id}>{label}</label></dt>
      <dd>
        <select id={id} className="stg-select" value={set ? "set" : option.chosen} disabled={busy || Boolean(set)}
          onChange={(event) => onChange(event.target.value)}>
          {set ? <option value="set">{choices[option.value] || option.value}</option> : null}
          <option value="auto">Automatic{auto ? ` (${auto})` : ""}</option>
          {Object.entries(choices).map(([value, text]) => <option key={value} value={value}>{text}</option>)}
        </select>
        {set ? <small>Set by {set}, so it cannot be changed here.</small> : note ? <small>{note}</small> : null}
      </dd>
    </div>
  );
}

function PathForm({ label, button, busy, onSave, children = null }) {
  const [path, setPath] = useState("");
  return (
    <form className="la-engine-path" onSubmit={(event) => { event.preventDefault(); if (path.trim()) onSave(path.trim()); }}>
      <label className="la-path"><span>{placed(label)}</span>
        <input value={path} onChange={(event) => setPath(event.target.value)} spellCheck={false} autoComplete="off" />
      </label>
      <div className="dialog-actions">
        {children}
        <button type="submit" className="la-go" disabled={busy || !path.trim()}>{button}</button>
      </div>
    </form>
  );
}

export default function EngineSettings() {
  const [status, setStatus] = useState(null);
  const [disk, setDisk] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [moving, setMoving] = useState(false);
  const latest = useRef(0);

  // The newest question wins, so a look that began before a change cannot undo it on screen.
  const look = useCallback(async () => {
    const ticket = ++latest.current;
    const [next, models] = await Promise.all([api.engineStatus(), api.localAiModels()]);
    if (ticket !== latest.current) return;
    setStatus(next);
    setDisk(models.disk);
  }, []);

  const installing = status?.install?.state === "running";
  useEffect(() => {
    look().catch((caught) => setError(caught.message));
    const timer = setInterval(() => { if (!document.hidden) look().catch(() => {}); }, installing ? 1000 : LOOK_EVERY_MS);
    return () => clearInterval(timer);
  }, [look, installing]);

  async function run(work) {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (caught) {
      setError(caught.message);
    }
    await look().catch(() => {});
    setBusy(false);
  }

  const problem = error || (status?.install?.state === "failed" ? status.install.error : "");
  const alert = problem ? <div className="neo-error" role="alert">{problem}</div> : null;
  if (!status) return alert || <p role="status" className="la-checking">Checking…</p>;
  if (!status.enabled) return <p>The built-in engine is turned off on this installation (NEO_NATIVE_RUNTIME_ENABLED).</p>;

  const { installed, choice, protection, options, device } = status;
  const usable = installed && (installed.verified || !installed.install_id);
  const loaded = status.instances.filter((each) => each.state === "ready");
  const events = [...status.memory_events].reverse();
  const save = (name) => (value) => run(() => api.saveEngineOption({ [name]: value }));

  return (
    <div className="la la-settings la-engine">
      {alert}
      <dl className="la-leaves">
        <div>
          <dt>Version</dt>
          <dd role="status">{versionText(status)}
            {usable || installing || choice.problems.length ? null : (
              <> <button type="button" className="la-link" disabled={busy} onClick={() => run(() => api.localAiEngineInstall())}>
                {installed ? "Repair" : "Install"} ({size(choice.download_bytes)})
              </button></>
            )}
            {choice.problems.map((each) => <small key={each}>{each}</small>)}
            {status.previous && !installing ? (
              <> <button type="button" className="la-link" disabled={busy} onClick={() => run(api.engineRollback)}>Go back to the previous version</button></>
            ) : null}
          </dd>
        </div>
        <div>
          <dt>Protection</dt>
          <dd>{protection.level === "full"
            ? "Full. It cannot read your files or Neo's data, only the model it runs, and it cannot use the internet."
            : "Basic. It only listens to Neo and never downloads anything, but the system does not keep it away from your files."}
            {protection.reason ? <small>Why: {protection.reason}.</small> : null}
          </dd>
        </div>
        <Choice id="engine-device" label="Runs models on" option={options.device} busy={busy}
          auto={options.device.chosen === "auto" ? PLACE[device.chosen] : ""} choices={{ gpu: "Graphics", cpu: "Processor" }}
          note={options.device.value === "gpu" && device.reason === "no_gpu"
            ? "The engine found no graphics it can use, so it uses the processor." : ""}
          onChange={save("device")} />
        <Choice id="engine-keep" label="Keeps an unused model loaded" option={options.keep_alive} busy={busy}
          auto="30 minutes" choices={KEEP} note="Less when memory runs short." onChange={save("keep_alive")} />
        <div>
          <dt>Loaded now</dt>
          <dd>{loaded.length ? loaded.map((each) => (
            <span className="la-engine-line" key={each.id}>{each.name}, {PLACE[each.device]}
              {each.held_bytes ? `, ${size(each.held_bytes)} of memory` : ""}</span>
          )) : "Nothing"}</dd>
        </div>
        <div>
          <dt>Speed</dt>
          <dd><SpeedCheck /></dd>
        </div>
        {disk ? (
          <div>
            <dt>New models are stored in</dt>
            <dd><span className="la-engine-folder">{disk.location}</span>
              <small>{disk.location_available ? `${size(disk.free_bytes)} free.` : "This folder cannot be reached now."}
                {" "}Models already here stay where they are.</small>
              {moving ? (
                <PathForm label="Another folder on this computer" button="Use this folder" busy={busy}
                  onSave={(path) => run(async () => { await api.setModelFolder(path); setMoving(false); })}>
                  <button type="button" onClick={() => setMoving(false)}>Cancel</button>
                </PathForm>
              ) : (
                <>
                  <button type="button" className="la-link" onClick={() => setMoving(true)}>Change folder</button>
                  {disk.location === disk.default_location ? null : (
                    <> <button type="button" className="la-link" disabled={busy} onClick={() => run(() => api.setModelFolder(null))}>Use Neo&apos;s own folder</button></>
                  )}
                </>
              )}
            </dd>
          </div>
        ) : null}
      </dl>

      {events.length ? (
        <details>
          <summary>Recent memory events</summary>
          <ul className="la-engine-events">
            {events.map((each) => (
              <li key={`${each.at} ${each.event} ${each.model}`}>
                <time dateTime={new Date(each.at * 1000).toISOString()}>{new Date(each.at * 1000).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</time>
                {" "}{eventText(each)}
              </li>
            ))}
          </ul>
        </details>
      ) : null}
      {usable || installing || !choice.asset ? null : (
        <details>
          <summary>Install from a file</summary>
          <p>For a computer without internet. Get <a href={choice.url} target="_blank" rel="noreferrer">{choice.asset}</a> on
            another one and copy it over. Neo only accepts this exact file.</p>
          <PathForm label="Where the file is on this computer" button="Install" busy={busy} onSave={(path) => run(() => api.localAiEngineInstall(path))} />
        </details>
      )}
    </div>
  );
}
