/** Pieces the setup screen and the model library share. */

import { useEffect, useRef, useState } from "react";

import { Modal } from "./App.jsx";
import { api } from "./api.js";
import { placed, size } from "./localAi.js";
import "./localAi.css";

/** What a model was found to be good at. Words carry the meaning, not colour alone. */
export function Uses({ model }) {
  return (
    <ul className="la-uses" aria-label={`What ${model.name} is good at`}>
      {model.uses.map((use) => (
        <li key={use.use} className={`la-use la-use-${use.level}`}>
          <span>{use.name}</span>
          <strong>{use.word}</strong>
          <small>{use.of ? `Tested: ${use.right} of ${use.of}${use.late ? `, ${use.late} ran out of time` : ""}` : ""}</small>
        </li>
      ))}
    </ul>
  );
}

export function Warnings({ model, most = 9 }) {
  const list = [...model.warnings];
  if (!model.fits_now && model.fit.tier !== "too_big") {
    list.unshift(`It needs about ${model.memory_gb.toFixed(1)} GB of free memory. Close some apps before using it.`);
  }
  if (!list.length) return null;
  return (
    <ul className="la-warnings">
      {list.slice(0, most).map((text) => <li key={text}>{placed(text)}</li>)}
    </ul>
  );
}

/** A model's own terms, shown before anything is downloaded. */
export function LicenceDialog({ model, busy, onAccept, onClose }) {
  const { licence } = model;
  return (
    <Modal title={`${model.name} has its own terms`} onClose={onClose} className="la-dialog">
      <p>{licence.summary || "Read its licence before you download it."}</p>
      <p><a href={licence.url} target="_blank" rel="noreferrer">Read the {licence.name}</a></p>
      <div className="dialog-actions">
        <button type="button" onClick={onClose}>Cancel</button>
        <button type="button" className="la-go" disabled={busy} onClick={onAccept}>Accept and download</button>
      </div>
    </Modal>
  );
}

/** Whether choosing a model needs an answer first. */
export function asksFirst({ effects, ask }) {
  return Boolean(ask) || effects.some((effect) => effect.kind === "worse");
}

/** One line after a switch that needed no question. */
export function movedText(name, config) {
  const chosen = (config.llms || []).find((entry) => entry.id === config.active_id);
  const moved = (config.moved_routes || []).length ? " Features that follow your chat model use it too." : "";
  const away = chosen?.on_this_computer === false ? ` What you write is sent to ${chosen.name}.` : "";
  return `Neo now uses ${name}.${moved}${away}`;
}

/** Where things would go, in words. */
export function Destination({ to }) {
  return (
    <>
      <strong>{to.provider}</strong> ({to.address}){to.nearby
        ? <>{placed(", another program on this computer")}. Neo cannot see whether it passes it on</> : null}
    </>
  );
}

/** Asked only when choosing a model would make something worse, or send things out. */
export function SwitchDialog({ name, effects, ask = null, busy, onConfirm, onClose }) {
  return (
    <Modal title={`Use ${name} for chat?`} onClose={onClose} className="la-dialog">
      {ask ? (
        <>
          <p>What you write goes to <Destination to={ask} />. That includes the conversation, attached
            files and pictures, and memories Neo adds to help answer.</p>
          <p>Neo asks this once for each service.</p>
        </>
      ) : null}
      <ul className="la-effects">
        {effects.map((effect) => (
          <li key={effect.text} className={`la-effect-${effect.kind}`}>{placed(effect.text)}</li>
        ))}
      </ul>
      <div className="dialog-actions">
        <button type="button" onClick={onClose}>Keep the current model</button>
        <button type="button" className="la-go" disabled={busy} onClick={onConfirm}>Use {name}</button>
      </div>
    </Modal>
  );
}

export function RemoveDialog({ model, busy, error, onConfirm, onClose }) {
  const [removing, setRemoving] = useState(false);
  const helper = model.kind === "embedding";

  async function remove() {
    setRemoving(true);
    await onConfirm();
    setRemoving(false);
  }

  return (
    <Modal title={`Remove ${model.name}?`} onClose={onClose} className="la-dialog">
      <p>This frees {size(model.total_bytes)}. Your chats and memories stay.</p>
      {helper ? <p>Neo will then search memories by words instead of meaning.</p> : null}
      {!helper && model.used_for.length ? (
        <p>You use it for: {model.used_for.join(", ")}. These stop working until you choose another model.</p>
      ) : null}
      <p>{placed("Other profiles on this computer may be using it too.")}
        {model.source === "catalogue" ? " You can download it again later." : " Neo only removes its own copy, not your file."}</p>
      {error ? <div className="neo-error" role="alert">{error}</div> : null}
      <div className="dialog-actions">
        <button type="button" onClick={onClose}>Keep it</button>
        <button type="button" className="la-danger" disabled={busy} onClick={remove}>{removing ? "Removing…" : "Remove"}</button>
      </div>
    </Modal>
  );
}

const IMPORT_STAGE = {
  engine: "Getting Neo's AI software ready",
  starting: "Starting",
  copying: "Copying the file",
  checking: "Trying the model",
  adding: "Adding it",
};

/** Choose a GGUF file. It is copied; the original is never touched. */
export function ImportDialog({ onDone, onClose }) {
  const [view, setView] = useState(null);
  const [path, setPath] = useState("");
  const [withPictures, setWithPictures] = useState(true);
  const [job, setJob] = useState(null);
  const [error, setError] = useState("");
  const latest = useRef(0);

  async function open(folder) {
    const ticket = ++latest.current;
    setError("");
    try {
      const next = await api.browseModelFiles(folder);
      if (ticket === latest.current) setView(next);
    } catch (caught) {
      if (ticket === latest.current) setError(caught.message);
    }
  }

  // An import goes on when this window is closed, so it may already be running.
  useEffect(() => {
    open(null);
    api.localAiImportStatus().then((now) => now.state === "running" && setJob(now), () => {});
  }, []);

  useEffect(() => {
    if (job?.state !== "running") return undefined;
    const timer = setTimeout(async () => {
      try {
        const next = await api.localAiImportStatus();
        setJob(next);
        if (next.state === "done") onDone(next);
        else if (next.state !== "running") setError(next.state === "failed" ? next.error : "");
      } catch {
        setJob({ ...job });
      }
    }, 700);
    return () => clearTimeout(timer);
  }, [job, onDone]);

  const files = view?.files || [];
  const eyes = files.find((file) => file.for_pictures);
  const pictures = eyes && files.some((file) => file.path === path) && withPictures ? eyes.path : null;

  async function start(event) {
    event.preventDefault();
    setError("");
    try {
      setJob(await api.localAiImport(path.trim(), pictures));
    } catch (caught) {
      setError(caught.message);
    }
  }

  if (job?.state === "running") {
    const percent = job.total ? Math.floor((100 * job.done) / job.total) : null;
    return (
      <Modal title="Adding your model" onClose={onClose} className="la-dialog">
        <p role="status">{IMPORT_STAGE[job.stage] || "Working"}…</p>
        {percent !== null ? <Bar percent={percent} label="Adding your model" /> : null}
        <p>You can close this window. Neo carries on.</p>
        <div className="dialog-actions">
          <button type="button" onClick={() => api.localAiImportCancel().catch(() => {})}>Cancel</button>
        </div>
      </Modal>
    );
  }

  return (
    <Modal title="Add a model file" onClose={onClose} className="la-dialog">
      <p>Choose a model in the GGUF format. Neo copies it and leaves your file alone. Only use files
        from people you trust: Neo has not tested them.</p>
      {view?.trail?.length ? (
        <nav className="open-folder-trail" aria-label="Folder path">
          {view.trail.map((part, index) => (
            <span key={part.path} className="open-folder-crumb">
              {index ? <span className="open-folder-crumb-sep">›</span> : null}
              <button type="button" disabled={part.path === view.path} onClick={() => open(part.path)}>{part.label}</button>
            </span>
          ))}
        </nav>
      ) : null}
      <form onSubmit={start}>
        <ul className="open-folder-list la-files">
          {files.filter((file) => !file.for_pictures).map((file) => (
            <li key={file.path}>
              <label className="la-file">
                <input type="radio" name="la-file" checked={path === file.path} onChange={() => setPath(file.path)} />
                <span>{file.name}</span>
                <small>{size(file.size)}</small>
              </label>
            </li>
          ))}
          {(view?.entries || []).map((entry) => (
            <li key={entry.path}>
              <button type="button" className="open-folder-item" onClick={() => open(entry.path)}>
                <span className="open-folder-item-name">{entry.name}</span>
              </button>
            </li>
          ))}
          {view && !files.length && !view.entries?.length ? <li className="open-folder-empty">Nothing here.</li> : null}
        </ul>
        {pictures || (eyes && files.some((file) => file.path === path)) ? (
          <label className="la-check">
            <input type="checkbox" checked={withPictures} onChange={(event) => setWithPictures(event.target.checked)} />
            <span>Also add {eyes.name}, so it can see pictures</span>
          </label>
        ) : null}
        <label className="la-path">
          <span>Or type where the file is</span>
          <input value={path} onChange={(event) => setPath(event.target.value)} spellCheck={false} autoComplete="off" />
        </label>
        {error ? <div className="neo-error" role="alert">{error}</div> : null}
        <div className="dialog-actions">
          <button type="button" onClick={onClose}>Cancel</button>
          <button type="submit" className="la-go" disabled={!path.trim()}>Add this model</button>
        </div>
      </form>
    </Modal>
  );
}

export function Bar({ percent, label }) {
  return (
    <div className="la-bar" role="progressbar" aria-label={label} aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
      <span style={{ width: `${percent}%` }} />
    </div>
  );
}

/** How fast the chat model is here, measured when someone asks. */
export function SpeedCheck() {
  const [job, setJob] = useState(null);
  useEffect(() => {
    if (job?.state !== "running") return undefined;
    const timer = setTimeout(async () => {
      try {
        const { job: next } = await api.localAiSpeedCheck();
        setJob({ ...next, model: job.model });
      } catch {
        setJob({ ...job });
      }
    }, 1000);
    return () => clearTimeout(timer);
  }, [job]);

  async function measure() {
    try {
      const { models } = await api.localAiModels();
      const used = models.find((model) => model.kind !== "embedding" && model.used_for.length);
      setJob({ ...(await api.localAiMeasure(used.id)), model: used.id });
    } catch (caught) {
      setJob({ state: "failed", error: caught.message });
    }
  }

  if (!job) return <button type="button" className="la-link" onClick={measure}>Measure its speed here (about a minute)</button>;
  if (job.state === "running") return <p className="la-small" role="status">Measuring. This takes about a minute…</p>;
  const best = job.result?.setups?.find((setup) => setup.device === job.result.device);
  if (!best) {
    return (
      <>
        <button type="button" className="la-link" onClick={measure}>Measure again</button>
        <p className="la-small" role="status">{job.error || "The speed could not be measured."}</p>
      </>
    );
  }
  // A token is about three quarters of a word.
  return <p className="la-small" role="status">It writes about {Math.round(best.write_tokens_per_second * 0.75)} words a second here.</p>;
}
