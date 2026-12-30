/**
 * Setting up Neo's AI: one choice, then it happens by itself.
 *
 * The person picks one of up to three models and presses a button. Everything after that
 * belongs to the server (see localAi.js), so this screen can be left at any moment.
 */

import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";

import { api } from "./api.js";
import { Progress } from "./LocalModels.jsx";
import { localAi, placed, progressOf, size, timeLeft } from "./localAi.js";
import { ImportDialog, LicenceDialog, SpeedCheck, Warnings } from "./localAiParts.jsx";
import Icon from "./WorkspaceIcon.jsx";
import "./localAi.css";

export const CHOICES = [
  { id: "fastest", label: "Fastest", about: "The quickest replies." },
  { id: "balanced", label: "Balanced", about: "Good answers for everyday use." },
  { id: "best", label: "Best quality", about: "The most capable model that runs well here." },
];

/** The choices to show: one, two, three or none, whatever this computer allows. */
export function cardsOf(catalogue) {
  const byId = new Map((catalogue?.models || []).map((model) => [model.id, model]));
  const cards = CHOICES
    .map((choice) => ({ ...choice, model: byId.get(catalogue?.choices?.[choice.id]) }))
    .filter((card) => card.model);
  // With a single suggestion, "Balanced" compares it with nothing.
  return cards.length === 1 ? [{ ...cards[0], label: "Recommended", only: true }] : cards;
}

function goodAt(model) {
  const good = model.uses.filter((use) => use.level === "good" || use.level === "fair").map((use) => use.name);
  return good.length ? `${good.join(", ")}.` : "";
}

function Choice({ card, checked, onPick }) {
  const { model } = card;
  return (
    <label className={`la-choice${checked ? " on" : ""}`}>
      <input type="radio" name="la-choice" value={card.id} checked={checked} onChange={onPick} />
      <span>
        <strong>{card.label}</strong>
        {card.id === "balanced" && !card.only ? <em>{placed("Recommended for this computer")}</em> : null}
        <small>{card.about}</small>
      </span>
      <b>{model.store_id ? "Already here" : size(model.download_bytes)}</b>
    </label>
  );
}

/** What the chosen one is like: one at a time, so the choice itself stays a short list. */
function About({ model }) {
  return (
    <div className="la-about">
      <dl className="la-facts">
        <div><dt>Good for</dt><dd>{goodAt(model)}</dd></div>
        <div><dt>Speed</dt><dd>{model.plain.speed} <em>(estimate)</em></dd></div>
        <div><dt>Memory</dt><dd>{model.memory_gb.toFixed(1)} GB while in use</dd></div>
        <div><dt>Model</dt><dd>{model.name}</dd></div>
      </dl>
      <Warnings model={model} most={4} />
    </div>
  );
}

function Totals({ model }) {
  const { setup } = model;
  if (!setup.download) return <p className="la-total">Nothing to download. {placed("It is already on this computer.")}</p>;
  const extra = setup.engine + setup.helper;
  return (
    <>
      <p className="la-total">
        <strong>{size(setup.download)} to download</strong>
        {extra ? `, including ${size(extra)} of other parts Neo needs` : ""}. It takes {size(setup.disk)} of
        disk space; {size(setup.free)} is free.
      </p>
      {setup.enough ? null : (
        <p className="la-problem" role="alert">
          There is not enough disk space. Neo needs {size(setup.disk + setup.keep_free)} free, which leaves some
          room for everything else. Free some space and check again, or choose a smaller model.
        </p>
      )}
    </>
  );
}

function Choose({ status, catalogue, error, reload, onLibrary, onProviders, onClose }) {
  const cards = cardsOf(catalogue);
  const [picked, setPicked] = useState("");
  const [asking, setAsking] = useState(null);
  const [importing, setImporting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const [slow, setSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setSlow(true), 5000);
    return () => clearTimeout(timer);
  }, []);

  const card = cards.find((item) => item.id === picked) || cards.find((item) => item.id === "balanced") || cards[0];
  const here = (catalogue?.models || []).filter((model) => model.store_id && !cards.some((item) => item.model === model));
  const nothing = catalogue?.nothing_to_suggest;

  async function start(model, licence = null) {
    if (busy) return;
    if (!licence && model.licence.custom && !model.store_id) {
      setAsking(model);
      return;
    }
    setBusy(true);
    setProblem("");
    try {
      await localAi.start(model.id, { licence });
    } catch (caught) {
      setProblem(caught.message);
      setAsking(null);
    } finally {
      setBusy(false);
    }
  }

  async function notNow() {
    localAi.later().catch(() => {});
    onClose();
  }

  return (
    <>
      <h1>Set up Neo&apos;s AI</h1>
      <p className="la-lead">
        The AI is what writes Neo&apos;s answers. {nothing || status.problem ? null : placed("This one runs on this computer, so your chats stay here.")}{" "}
        {cards.length ? placed(catalogue.machine.summary) : null}
      </p>
      {catalogue?.memory.note ? <p className="la-note">{placed(catalogue.memory.note)}</p> : null}

      {status.problem ? (
        <section className="la-pick">
          <h2>{placed("Neo's AI cannot run on this computer")}</h2>
          <p>{status.problem}</p>
        </section>
      ) : error ? (
        <section className="la-pick" role="alert">
          <h2>{placed("Neo could not check this computer")}</h2>
          <p>{error}</p>
          <button type="button" className="neo-button" onClick={reload}>Try again</button>
        </section>
      ) : !catalogue ? (
        <p className="la-checking" role="status">{placed(slow ? "Still checking this computer" : "Checking this computer")}</p>
      ) : cards.length ? (
        <form className="la-pick" onSubmit={(event) => { event.preventDefault(); start(card.model); }}>
          <fieldset>
            <legend>{cards.length === 1 ? "The one that suits this computer" : "Which one should Neo use?"}</legend>
            {cards.map((item) => (
              <Choice key={item.id} card={item} checked={item === card} onPick={() => setPicked(item.id)} />
            ))}
          </fieldset>
          <About model={card.model} />
          <div className="la-start">
            <Totals model={card.model} />
            {problem ? <p className="la-problem" role="alert">{problem}</p> : null}
            <button type="submit" className="neo-button primary" disabled={busy || !card.model.setup.enough}>
              {busy ? "Starting" : card.model.setup.download ? "Download and set up" : "Set it up"}
            </button>
          </div>
        </form>
      ) : (
        <section className="la-pick">
          <h2>{placed(nothing?.title || "There is no model to suggest")}</h2>
          <p>{placed(nothing?.detail || "")}</p>
          <p>You can use a cloud provider or Ollama instead, add a model file of your own, or look at all the
            models and choose one yourself. Neo works without AI too: notes, calendar, files and tasks.</p>
          <div className="la-buttons">
            <button type="button" className="neo-button primary" onClick={onProviders}>Use a cloud provider or Ollama</button>
            <button type="button" className="neo-button" onClick={onLibrary}>See all models</button>
            <button type="button" className="neo-button" onClick={reload}>Check again</button>
          </div>
          {problem ? <p className="la-problem" role="alert">{problem}</p> : null}
        </section>
      )}

      {here.length && !status.problem ? (
        <section className="la-section">
          <h2>{placed("Already on this computer")}</h2>
          <ul className="la-items">
            {here.map((model) => (
              <li key={model.id} className="la-item">
                <div className="la-item-main"><strong>{model.name}</strong></div>
                <div className="la-item-actions">
                  <button type="button" className="neo-button" aria-label={`Use ${model.name}`} disabled={busy} onClick={() => start(model)}>Use it</button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      ) : null}

      <nav className="la-other" aria-label="Other ways to start">
        {status.problem || nothing ? null : <button type="button" onClick={onLibrary}>See all models</button>}
        {status.problem ? null : <button type="button" onClick={() => setImporting(true)}>Add a model file</button>}
        {nothing ? null : <button type="button" onClick={onProviders}>Use a cloud provider or Ollama</button>}
        <button type="button" onClick={notNow}>Not now</button>
      </nav>
      <p className="la-small">Models come from Hugging Face, which sees which one you download. Nothing you write is sent there.</p>

      {asking ? (
        <LicenceDialog model={asking} busy={busy} onClose={() => setAsking(null)} onAccept={() => start(asking, asking.licence.id)} />
      ) : null}
      {importing ? <ImportDialog onClose={() => setImporting(false)} onDone={onLibrary} /> : null}
    </>
  );
}

/** One stage: done with a check, the present one with the dot of what is live, the rest open. */
function Step({ name, state, children }) {
  return (
    <li className={state}>
      {state === "done" ? <Icon name="check" /> : <i aria-hidden="true" />}
      <span>{name}</span>
      <small>{children}</small>
    </li>
  );
}

function GettingReady({ state, onClose }) {
  const { status, finishing, outcome, reconnecting } = state;
  const progress = progressOf(status);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState("");
  const { item } = progress;
  const failed = outcome?.result === "failed";
  const kept = outcome?.result === "kept";
  const trying = finishing || (progress.state === "finish" && !failed && !kept);
  const name = status.model?.name || "The model";
  const helper = (status.downloads || []).find((each) => each.model_id === status.helper?.id);
  const helperHere = status.helper?.installed || helper?.state === "installed";

  async function run(action) {
    if (busy) return;
    setBusy(true);
    setProblem("");
    try {
      await action();
    } catch (caught) {
      setProblem(caught.message);
    } finally {
      setBusy(false);
    }
  }

  async function carryOn() {
    if (!progress.engineHere && status.install?.state !== "running") await localAi.installEngine();
    if (progress.retry === "resume") await localAi.act(item.id, "resume");
    else if (progress.retry === "model") {
      // Its licence, if it has one, was accepted when setup began.
      await localAi.start(status.model.id, { licence: status.model.licence });
    }
  }

  const heading = failed ? `${name} did not start`
    : kept ? `${name} is ready`
      : trying ? "Almost ready"
        : progress.state === "stopped" ? (item?.reason === "user" ? "Setup is paused" : "Setup needs you")
          : "Getting Neo ready";
  const line = failed ? outcome.message
    : kept ? `You chose ${outcome.kept} meanwhile, so Neo still uses that.`
      : trying ? `Starting ${name} for the first time. This can take a minute.`
        : progress.state === "stopped" ? (progress.message || "Your progress is saved.")
          : progress.state === "waiting" ? "The download was interrupted. Nothing is lost, and Neo will try again by itself."
            : "You can use the rest of Neo meanwhile.";

  return (
    <>
      <h1>{heading}</h1>
      {/* Milestones only: a screen reader is not read every percent. */}
      <p className="la-lead" role="status">{line}</p>
      {failed || kept ? null : (
        <>
          <p className="la-percent" aria-hidden="true">{trying ? 100 : progress.percent}%</p>
          <Progress percent={trying ? 100 : progress.percent} label="Setting up" />
          <p className="la-figures">
            {trying ? null : (
              <>
                <span>{size(progress.done)} of {size(progress.total)}</span>
                {progress.state === "working" && progress.speed ? <span>{size(progress.speed)} a second</span> : null}
                {progress.state === "working" ? <span>{timeLeft(progress.secondsLeft)}</span> : null}
                {reconnecting ? <span>Reconnecting</span> : null}
              </>
            )}
          </p>
          <ul className="la-stages">
            <Step name="Neo's AI software" state={progress.engineHere ? "done" : "now"}>
              {progress.engineHere ? "Done" : status.install?.state === "running" ? "Downloading" : "Waiting"}
            </Step>
            <Step name={name} state={progress.installed ? "done" : progress.engineHere ? "now" : "later"}>
              {progress.installed ? "Done"
                : item?.state === "verifying" ? "Checking the download is complete"
                  : item?.state === "downloading" ? `${progress.percent}%`
                    : item?.state === "queued" ? "Next" : "Stopped"}
            </Step>
            <Step name="First test" state={trying ? "now" : "later"}>{trying ? "Now" : "After the download"}</Step>
            <Step name="Memory search" state={helperHere ? "done" : "later"}>
              {helperHere ? "Done" : "Last. You can chat before it is here"}
            </Step>
          </ul>
        </>
      )}
      {problem ? <p className="la-problem" role="alert">{problem}</p> : null}

      {confirming ? (
        <div className="la-confirm" role="group" aria-label="Cancel setup?">
          <p>Stop and delete the {size(item?.done)} downloaded so far?</p>
          <div className="la-buttons">
            <button type="button" className="neo-button" autoFocus onClick={() => setConfirming(false)}>Keep downloading</button>
            <button type="button" className="neo-button danger" disabled={busy}
              onClick={() => run(async () => { await localAi.cancel(); setConfirming(false); })}>Stop and delete</button>
          </div>
        </div>
      ) : (
        <div className="la-buttons">
          {failed ? (
            <>
              <button type="button" className="neo-button primary" disabled={busy} onClick={() => localAi.finish()}>Try again</button>
              <button type="button" className="neo-button" disabled={busy} onClick={() => run(localAi.cancel)}>Choose another model</button>
            </>
          ) : kept ? (
            <>
              <button type="button" className="neo-button primary" onClick={() => localAi.finish(true)}>Use {name}</button>
              <button type="button" className="neo-button" disabled={busy}
                onClick={() => run(async () => { await localAi.cancel(); onClose(); })}>Keep {outcome.kept}</button>
            </>
          ) : trying ? null : (
            <>
              {progress.state === "stopped" || progress.state === "waiting" ? (
                <button type="button" className="neo-button primary" disabled={busy} onClick={() => run(carryOn)}>
                  {item?.reason === "user" ? "Resume" : progress.state === "waiting" ? "Try now" : "Try again"}
                </button>
              ) : item ? (
                <button type="button" className="neo-button" disabled={busy || item.state === "verifying"}
                  onClick={() => run(() => localAi.act(item.id, "pause"))}>Pause</button>
              ) : null}
              <button type="button" className="neo-button" disabled={busy}
                onClick={() => (item?.done ? setConfirming(true) : run(localAi.cancel))}>Cancel</button>
            </>
          )}
          <button type="button" className="neo-button" onClick={onClose}>Use Neo meanwhile</button>
        </div>
      )}
      <p className="la-small">{placed("You can close this page. Keep Neo running and this computer awake.")}</p>
    </>
  );
}

const READINESS = { ready: "Ready", limited: "Limited", unavailable: "Not available" };

function Ready({ outcome, onChat }) {
  const [features, setFeatures] = useState([]);
  useEffect(() => {
    let alive = true;
    api.llmFeatures().then((body) => alive && setFeatures(body.features), () => {});
    return () => { alive = false; };
  }, []);
  // What is worth knowing about a model that does it all is said once, not per feature.
  const remarks = new Set(features.filter((feature) => feature.state === "ready" && feature.why).map((feature) => feature.why));
  return (
    <>
      <h1>Neo is ready</h1>
      <p className="la-lead" role="status">{outcome.name} {placed("answered a test message on this computer.")}</p>
      <ul className="la-stages">
        {features.map((feature) => (
          <li key={feature.feature} className={feature.state === "ready" ? "done" : "short"}>
            {feature.state === "ready" ? <Icon name="check" /> : <i aria-hidden="true" />}
            <span>
              {feature.name}
              {feature.state !== "ready" ? <em>{placed(`${feature.why} ${feature.fix}`.trim())}</em> : null}
            </span>
            <small>{READINESS[feature.state]}</small>
          </li>
        ))}
      </ul>
      {[...remarks].map((remark) => <p key={remark} className="la-small">{placed(remark)}</p>)}
      <p className="la-small">Web answers and Research send your search words to a search service. {placed("The AI itself stays on this computer.")}</p>
      <div className="la-buttons">
        <button type="button" className="neo-button primary" autoFocus onClick={onChat}>Start chatting</button>
        <SpeedCheck />
      </div>
    </>
  );
}

export default function LocalSetup({ onLibrary, onProviders, onClose }) {
  const state = useSyncExternalStore(localAi.subscribe, localAi.get, localAi.get);
  const [catalogue, setCatalogue] = useState(null);
  const [error, setError] = useState("");
  const latest = useRef(0);
  const progress = progressOf(state.status);
  const ready = state.outcome?.result === "ready";
  const choosing = !ready && !state.outcome && !state.finishing && ["idle", "done"].includes(progress.state);

  const load = useCallback(async (fresh = false) => {
    const ticket = ++latest.current;
    setError("");
    try {
      const body = await api.localAiCatalogue({ fresh });
      if (ticket === latest.current) setCatalogue(body);
    } catch (caught) {
      if (ticket === latest.current) setError(caught.message);
    }
  }, []);
  useEffect(() => {
    if (choosing) load();
  }, [choosing, load]);
  // The sidebar card has said what there was to say once this screen was looked at.
  useEffect(() => () => {
    if (localAi.get().outcome?.result === "ready") localAi.seen();
  }, []);

  if (!state.status) return <main className="ws-panel la"><p className="la-checking" role="status">Loading</p></main>;
  return (
    <main className="ws-panel la">
      <div className="la-inner">
        {ready ? <Ready outcome={state.outcome} onChat={onClose} />
          : choosing ? (
            <Choose status={state.status} catalogue={catalogue} error={error} reload={() => load(true)}
              onLibrary={onLibrary} onProviders={onProviders} onClose={onClose} />
          ) : <GettingReady state={state} onClose={onClose} />}
      </div>
    </main>
  );
}
