/**
 * The models on this computer, and the ones Neo can download.
 *
 * What is installed and what is not are separate lists. Every model can be chosen here,
 * also one Neo would not suggest; its warnings are shown before the button.
 */

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { api } from "./api.js";
import { GoalChips, Progress, Specs, TIER_LABEL, readRememberedGoals, rememberGoals, specLine, toggleGoal } from "./LocalModels.jsx";
import { localAi, placed, progressOf, size, timeLeft } from "./localAi.js";
import { ImportDialog, LicenceDialog, RemoveDialog, SwitchDialog, Uses, Warnings, asksFirst, movedText } from "./localAiParts.jsx";
import { CHOICES } from "./LocalSetup.jsx";
import Icon from "./WorkspaceIcon.jsx";
import "./localAi.css";

const DOWNLOAD_STATE = {
  queued: "Waiting for its turn",
  verifying: "Checking the download is complete",
  failed: "Stopped",
};

function Download({ item, name, run, onAgain }) {
  const percent = item.total ? Math.floor((100 * item.done) / item.total) : 0;
  const waiting = ["queued", "downloading", "verifying"].includes(item.state);
  const text = item.state === "downloading"
    ? [`${size(item.done)} of ${size(item.total)}`, item.bytes_per_second ? `${size(item.bytes_per_second)} a second` : "", timeLeft(item.seconds_left ?? NaN)].filter(Boolean).join(", ")
    : item.state === "paused"
      ? (item.resumes_itself ? `Interrupted at ${percent}%. Neo will try again by itself.` : item.message || `Paused at ${percent}%`)
      : item.message || DOWNLOAD_STATE[item.state];
  return (
    <li className="la-item">
      <div className="la-item-main">
        <strong>{name}</strong>
        <span>{text}</span>
        <Progress percent={percent} label={`Downloading ${name}`} />
      </div>
      <div className="la-item-actions">
        {waiting && item.state !== "verifying" ? (
          <button type="button" className="neo-button" aria-label={`Pause ${name}`} onClick={() => run(() => localAi.act(item.id, "pause"))}>Pause</button>
        ) : null}
        {item.state === "paused" ? (
          <button type="button" className="neo-button" aria-label={`Resume ${name}`} onClick={() => run(() => localAi.act(item.id, "resume"))}>Resume</button>
        ) : null}
        {item.state === "failed" ? (
          <button type="button" className="neo-button" aria-label={`Try ${name} again`} onClick={onAgain}>Try again</button>
        ) : null}
        <button type="button" className="neo-button" aria-label={`Cancel ${name}`} title="Stop and delete what was downloaded"
          onClick={() => run(() => localAi.act(item.id, "cancel"))}>Cancel</button>
      </div>
    </li>
  );
}

function Installed({ model, active, failed, onUse, onRemove }) {
  const helper = model.kind === "embedding";
  const about = !model.available ? "Its files cannot be found. If they are on an external drive, connect it."
    : helper ? "A small helper that finds memories by meaning."
      : model.used_for.length ? `${model.used_for.join(", ")}.`
        : active ? ""
          : model.source === "catalogue" ? "Not in use." : "Added by you. Neo has not tested it.";
  return (
    <li className="la-item">
      <div className="la-item-main">
        <strong>{helper ? "Memory search" : model.name}</strong>
        {active ? <em className="on">In use</em> : null}
        <span>{about} {failed ? "It failed Neo's everyday test. " : ""}{size(model.total_bytes)} on disk.</span>
      </div>
      <div className="la-item-actions">
        {!helper && !active && model.available ? (
          <button type="button" className="neo-button" aria-label={`Use ${model.name}`} onClick={onUse}>Use</button>
        ) : null}
        <button type="button" className="neo-button" aria-label={`Remove ${helper ? "memory search" : model.name}`} onClick={onRemove}>Remove</button>
      </div>
    </li>
  );
}

function Available({ model, label, open, busy, onToggle, onGet }) {
  const short = model.fit.tier === "too_big" ? TIER_LABEL.too_big
    : `${size(model.setup.download)} download. ${model.fits_now ? "Fits in memory now." : "Close some apps before using it."}`;
  return (
    <li className="la-item">
      <div className="la-item-main">
        <button type="button" className="la-more" aria-expanded={open} onClick={onToggle}>
          <Icon name="next" />{model.name}
        </button>
        {label ? <em>{label}</em> : model.tested && !model.passed ? <em className="warn">Failed Neo&apos;s test</em> : null}
        <span>{placed(short)}</span>
      </div>
      <div className="la-item-actions">
        <button type="button" className="neo-button" aria-label={`Download ${model.name}`} disabled={busy || !model.setup.enough} onClick={onGet}>Download</button>
      </div>
      {open ? (
        <div className="la-details">
          <p>{placed(model.plain.fit)}</p>
          <Warnings model={model} />
          <Uses model={model} />
          <dl className="la-facts">
            <div><dt>Download</dt><dd>{size(model.setup.download)} with everything it needs, {size(model.setup.disk)} on disk</dd></div>
            <div><dt>Memory</dt><dd>About {model.memory_gb.toFixed(1)} GB while in use (estimate)</dd></div>
            <div><dt>Speed</dt><dd>{model.plain.speed} <em>(estimate)</em></dd></div>
            <div><dt>Licence</dt><dd><a href={model.licence.url} target="_blank" rel="noreferrer">{model.licence.name}</a></dd></div>
          </dl>
          {model.setup.enough ? null : (
            <p className="la-problem">There is not enough disk space: Neo needs {size(model.setup.disk + model.setup.keep_free)} free, and {size(model.setup.free)} is.</p>
          )}
        </div>
      ) : null}
    </li>
  );
}

export default function LocalLibrary({ llms = [], activeLlmId = "", onSetup, onModelChanged }) {
  const state = useSyncExternalStore(localAi.subscribe, localAi.get, localAi.get);
  const [goals, setGoals] = useState([]);
  const [chosen, setChosen] = useState(() => (readRememberedGoals().length ? readRememberedGoals() : ["chat"]));
  const [catalogue, setCatalogue] = useState(null);
  const [stored, setStored] = useState(null);
  const [ollama, setOllama] = useState(false);
  const [openId, setOpenId] = useState(null);
  const [showAll, setShowAll] = useState(false);
  const [dialog, setDialog] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  //: Apart from `error`: the list is read again by itself, and must not wipe what a press led to.
  const [unread, setUnread] = useState("");
  const [notice, setNotice] = useState("");
  const latest = useRef(0);
  const { status } = state;

  const chosenKey = chosen.join(",");
  const load = useCallback(async (fresh = false) => {
    const ticket = ++latest.current;
    try {
      const [nextCatalogue, nextStored] = await Promise.all([
        api.localAiCatalogue({ goals: chosenKey.split(","), fresh }), api.localAiModels()]);
      if (ticket !== latest.current) return;
      setCatalogue(nextCatalogue);
      setStored(nextStored);
      setUnread("");
    } catch (caught) {
      if (ticket === latest.current) setUnread(caught.message);
    }
  }, [chosenKey]);

  useEffect(() => {
    let alive = true;
    api.localModelGoals().then((body) => alive && setGoals(body.goals || []), () => {});
    api.localModelsInstalled().then((body) => alive && setOllama(body.engine_available), () => {});
    return () => { alive = false; };
  }, []);

  // Read again whenever a download ends, however it ended.
  const downloads = (status?.downloads || []).filter((item) => !["installed", "cancelled"].includes(item.state));
  const installedKey = (status?.downloads || []).filter((item) => item.state === "installed").length;
  const listed = `${downloads.length}:${installedKey}:${status?.chat?.model_id}`;
  useEffect(() => { load(); }, [load, listed]);

  async function run(action) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await action();
    } catch (caught) {
      setError(caught.message);
    } finally {
      setBusy(false);
    }
  }

  function get(model, licence = null) {
    if (!licence && model.licence.custom) {
      setDialog({ kind: "licence", model });
      return;
    }
    run(async () => {
      setDialog(null);
      await localAi.start(model.id, { licence, use: false });
      setNotice(`${model.name} is downloading. You can leave this page.`);
    });
  }

  async function choose(entry, told = false) {
    const config = await api.selectLlm(entry.id, told);
    setDialog(null);
    onModelChanged(config);
    setNotice(movedText(entry.name, config));
    await Promise.all([localAi.refresh(), load()]);
  }

  /** Choosing a model asks first only when something would get worse or leave the computer. */
  function use(name, find) {
    run(async () => {
      const entry = { ...(await find()), name };
      const { effects, ask } = await api.llmEffects(entry.id);
      if (asksFirst({ effects, ask })) setDialog({ kind: "switch", entry, effects, ask });
      else await choose(entry);
    });
  }

  async function storedEntry(modelName) {
    const { llms: entries } = await api.llms();
    const entry = entries.find((each) => each.provider === "native" && each.model === modelName && each.enabled);
    if (!entry) throw new Error("Neo has not listed this model yet. Try again in a moment.");
    return entry;
  }

  const labels = new Map(CHOICES.map((choice) => [catalogue?.choices?.[choice.id], choice.label]));
  const busyIds = new Set(downloads.map((item) => item.model_id));
  const offered = (catalogue?.models || []).filter((model) => !model.store_id && !busyIds.has(model.id));
  const fitting = offered.filter((model) => model.fit.tier !== "too_big");
  const shown = showAll ? offered : fitting.slice(0, 6);
  // The list as it is now: what a model is used for may have changed since the press.
  const removing = dialog?.kind === "remove" && stored?.models.find((model) => model.id === dialog.id);
  const active = llms.find((entry) => entry.id === activeLlmId);
  const fromOllama = ollama ? llms.filter((entry) => entry.provider === "ollama" && entry.enabled) : [];
  const { state: setupState } = progressOf(status);

  return (
    <main className="ws-panel la">
      <div className="la-inner">
        <header className="la-head">
          <h1>Local models</h1>
          <div className="la-head-actions">
            <button type="button" className="neo-button" onClick={() => setDialog({ kind: "import" })}>Add a model file</button>
            <button type="button" className="neo-button" onClick={() => run(() => load(true))} disabled={busy}>Check again</button>
          </div>
          <p className="la-lead">
            {placed("A model is the AI that writes Neo's answers. The ones you download here run on this computer.")}{" "}
            {catalogue ? placed(catalogue.machine.summary) : placed("Checking this computer.")}
          </p>
          {catalogue ? (
            <Specs parts={[
              ...specLine(catalogue.machine).split(" · "),
              `${catalogue.memory.available_gb} GB free now`,
              stored ? `Models use ${size(stored.disk.models_bytes + stored.disk.unfinished_bytes)}` : "",
              stored ? `${size(stored.disk.free_bytes)} of disk free` : "",
            ]} />
          ) : null}
        </header>

        {catalogue?.memory.note ? <p className="la-note">{placed(catalogue.memory.note)}</p> : null}
        {status?.problem ? <p className="la-problem">{status.problem}</p> : null}
        {(error && !dialog) || unread ? <div className="neo-error" role="alert">{(!dialog && error) || unread}</div> : null}
        <p className="la-notice" role="status">{notice}</p>
        {status && !status.chat.ready && !["working", "finish"].includes(setupState) ? (
          <section className="la-pick">
            <h2>Neo has no working model for chat yet</h2>
            <p>{placed("Neo can pick one that suits this computer, download it and try it.")}</p>
            <div className="la-buttons"><button type="button" className="neo-button primary" onClick={onSetup}>Set it up for me</button></div>
          </section>
        ) : null}

        {downloads.length ? (
          <section className="la-section">
            <h2>Downloading</h2>
            <ul className="la-items">
              {downloads.map((item) => (
                <Download key={item.id} item={item} name={item.model_id === status.helper?.id ? "Memory search" : item.name} run={run}
                  onAgain={() => run(() => localAi.act(item.id, "resume"))} />
              ))}
            </ul>
          </section>
        ) : null}

        <section className="la-section">
          <h2>{placed("On this computer")}</h2>
          {stored?.models.length ? (
            <ul className="la-items">
              {stored.models.map((model) => (
                <Installed key={model.id} model={model}
                  active={active?.provider === "native" && active.model === model.id}
                  failed={catalogue?.models.some((each) => each.store_id === model.id && each.tested && !each.passed)}
                  onUse={() => use(model.name, () => storedEntry(model.id))}
                  onRemove={() => setDialog({ kind: "remove", id: model.id })} />
              ))}
            </ul>
          ) : <p className="la-small">{stored ? "Nothing yet. What you download is listed here." : "Loading"}</p>}
        </section>

        {fromOllama.length ? (
          <section className="la-section">
            <h2>From Ollama</h2>
            <ul className="la-items">
              {fromOllama.map((entry) => (
                <li className="la-item" key={entry.id}>
                  <div className="la-item-main">
                    <strong>{entry.model}</strong>
                    {entry.id === activeLlmId ? <em className="on">In use</em> : null}
                    <span>Managed in Ollama. Neo never removes it.</span>
                  </div>
                  {entry.id === activeLlmId ? null : (
                    <div className="la-item-actions">
                      <button type="button" className="neo-button" aria-label={`Use ${entry.model}`} onClick={() => use(entry.model, async () => entry)}>Use</button>
                    </div>
                  )}
                </li>
              ))}
            </ul>
          </section>
        ) : null}

        <section className="la-section">
          <h2>More you can download</h2>
          {goals.length ? (
            <GoalChips goals={goals} selected={chosen} onToggle={(id) => setChosen((current) => {
              const next = toggleGoal(current, id);
              if (next !== current) rememberGoals(next);
              return next;
            })} />
          ) : null}
          {catalogue?.nothing_to_suggest ? (
            <p className="la-note"><strong>{placed(catalogue.nothing_to_suggest.title)}.</strong> {placed(catalogue.nothing_to_suggest.detail)}</p>
          ) : null}
          {shown.length ? (
            <ul className="la-items">
              {shown.map((model) => (
                <Available key={model.id} model={model} label={labels.get(model.id)} open={openId === model.id} busy={busy || Boolean(status?.problem)}
                  onToggle={() => setOpenId(openId === model.id ? null : model.id)} onGet={() => get(model)} />
              ))}
            </ul>
          ) : catalogue ? <p className="la-small">{offered.length ? placed("Nothing else fits on this computer.") : "You have them all."}</p> : null}
          {offered.length > fitting.slice(0, 6).length ? (
            <button type="button" className="la-link" aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
              {showAll ? "Show fewer" : `Show all ${offered.length} models`}
            </button>
          ) : null}
        </section>

        {status ? (
          <label className="la-check la-setting">
            <input type="checkbox" checked={status.auto_resume} disabled={busy} onChange={(event) => {
              const on = event.target.checked;
              run(() => localAi.autoResume(on));
            }} />
            <span>Carry on with interrupted downloads by itself<small>{placed("Also after Neo or this computer restarts. Downloads you paused stay paused.")}</small></span>
          </label>
        ) : null}
      </div>

      {dialog?.kind === "licence" ? (
        <LicenceDialog model={dialog.model} busy={busy} onClose={() => setDialog(null)} onAccept={() => get(dialog.model, dialog.model.licence.id)} />
      ) : null}
      {dialog?.kind === "switch" ? (
        <SwitchDialog name={dialog.entry.name} effects={dialog.effects} ask={dialog.ask} busy={busy} onClose={() => setDialog(null)}
          onConfirm={() => run(() => choose(dialog.entry, Boolean(dialog.ask)))} />
      ) : null}
      {removing ? (
        <RemoveDialog model={removing} busy={busy} error={error} onClose={() => { setDialog(null); setError(""); }}
          onConfirm={() => run(async () => {
            await api.localAiRemove(removing.id);
            setDialog(null);
            setNotice(`${removing.kind === "embedding" ? "Memory search" : removing.name} was removed.`);
            onModelChanged(await api.llms());
            await Promise.all([localAi.refresh(), load()]);
          })} />
      ) : null}
      {dialog?.kind === "import" ? (
        <ImportDialog onClose={() => setDialog(null)} onDone={(done) => {
          setDialog(null);
          setNotice(done.already_present ? "That model was already here." : "Your model was added.");
          load();
        }} />
      ) : null}
    </main>
  );
}
