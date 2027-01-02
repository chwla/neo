import { Component, Suspense, lazy, useEffect, useState } from "react";

import { API_BASE } from "./api.js";

const LOOK_AGAIN_MS = 2000;
//: What kept code from arriving, apart from an error in the code itself.
const undelivered = new WeakSet();
//: A style sheet that failed once is never fetched again on the same page, so whatever needs it
//: would open without its looks. From then on only a reload helps.
let onlyReload = null;

/** Why a part of Neo is not here, in the same place wherever that part would have been. */
export function PartMissing({ error, quiet }) {
  const fetched = undelivered.has(error);
  const [running, setRunning] = useState(fetched ? null : true);
  const [wasOff, setWasOff] = useState(false);
  useEffect(() => {
    if (running) return undefined;
    let over = false;
    const look = async () => {
      const up = await fetch(`${API_BASE}/health/live`, { cache: "no-store" }).then((answer) => answer.ok, () => false);
      if (over) return;
      setRunning(up);
      if (!up) setWasOff(true);
    };
    const timer = setTimeout(look, running === null ? 0 : LOOK_AGAIN_MS);
    const again = running === false ? setInterval(look, LOOK_AGAIN_MS) : 0;
    return () => { over = true; clearTimeout(timer); clearInterval(again); };
  }, [running]);
  if (running === null || (quiet && !running)) return null;
  return (
    <div className="part-missing" role="alert">
      <p>{partMissing({ fetched, running, wasOff })}</p>
      {running ? <button type="button" className="neo-button primary" onClick={() => window.location.reload()}>Reload</button> : null}
    </div>
  );
}

export function partMissing({ fetched, running, wasOff }) {
  if (!fetched) return "Something went wrong here. Reload Neo to try again.";
  if (!running) return "Neo is not running. Start it again to go on.";
  return wasOff ? "Neo is running again. Reload this page to go on."
    : "This part of Neo did not load. That happens after an update. Reload this page to go on.";
}

class PanelErrorBoundary extends Component {
  state = { error: null };

  static getDerivedStateFromError(error) {
    return { error: error ?? new Error("unknown") };
  }

  render() {
    if (this.state.error) return <PartMissing error={this.state.error} quiet={this.props.quiet} />;
    return this.props.children;
  }
}

// Each view owns its loading boundary so opening a panel never hides the chat
// or discards an unsent draft while its code downloads.
//
// `preload()` starts the same download early (see panelPreload.js) and shares
// it with the first real open. A failed preload is forgotten, so the real open
// tries again rather than inheriting a failure from the background. Each
// mounted panel picks its component once: one already downloaded renders at
// once, with no loading flash; one that is not keeps the fallback above. An
// open panel never swaps component type under its own state. A part that appears only
// when there is something to say passes `null` as its fallback.
export function lazyPanel(load, fallback = <p className="view-loading" role="status" aria-live="polite">Loading…</p>) {
  let resolved = null;
  let inflight = null;
  const preload = () => {
    if (resolved) return Promise.resolve(resolved);
    if (onlyReload) return Promise.reject(onlyReload);
    if (!inflight) {
      inflight = load().then(
        (module) => {
          resolved = module.default;
          return resolved;
        },
        (error) => {
          inflight = null;
          if (error instanceof Object) undelivered.add(error);
          if (/preload CSS/.test(error?.message)) onlyReload = error;
          throw error;
        },
      );
    }
    return inflight;
  };
  // Made anew for each opening: React keeps a failed one failed.
  const arriving = () => lazy(() => preload().then((component) => ({ default: component })));
  function DeferredPanel(props) {
    const [Panel] = useState(() => resolved ?? arriving());
    return (
      <PanelErrorBoundary quiet={fallback === null}>
        <Suspense fallback={fallback}>
          <Panel {...props} />
        </Suspense>
      </PanelErrorBoundary>
    );
  }
  DeferredPanel.preload = preload;
  DeferredPanel.isLoaded = () => resolved !== null;
  return DeferredPanel;
}
