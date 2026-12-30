import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { Modal } from "./App.jsx";
import "./externalAgents.css";

/**
 * The part of signing in to a coding CLI that needs a browser.
 *
 * Opened by Settings > Coding apps, and only when there is genuinely something for
 * a person to do. Turning the feature on, re-probing the CLI and starting its
 * sign-in have already happened by the time this mounts -- the panel does that
 * behind its button, and an engine that was installed and signed in all along
 * simply goes green without this ever appearing.
 *
 * The sign-in itself happens in the CLI's own window, which Neo opens, on the
 * vendor's own page. No address or code passes through here: this only waits, and
 * closes the moment the CLI reports itself signed in. The other reason to be here is
 * a CLI that is not installed.
 *
 * The states are the ones the API returns, so there is no second opinion here
 * about what is wrong with an engine.
 */

const POLL_MS = 1000;

export default function ExternalAgentSetup({ executor, name, initial, onClose, onConnected }) {
  // Seeded from the connect that has already happened. This dialog is only
  // mounted once that call came back needing something, so starting in a
  // "checking..." state would be a spinner for work that is already done.
  const [phase, setPhase] = useState(initial?.state || "connecting");
  const [login, setLogin] = useState(initial?.login || null);
  const [engine, setEngine] = useState(initial?.engine || null);
  const [error, setError] = useState(initial?.error || "");
  // Guards the one-shot close: a retry and the poll can both observe "ready",
  // and reporting the same engine connected twice would re-probe for nothing.
  const settled = useRef(false);

  const label = engine?.name || name || "this app";

  const finish = useCallback(() => {
    if (settled.current) return;
    settled.current = true;
    onConnected?.(executor);
    onClose();
  }, [executor, onConnected, onClose]);

  const connect = useCallback(async () => {
    setPhase("connecting");
    setError("");
    try {
      const result = await api.connectExternalAgent(executor);
      setEngine(result.engine || null);
      setLogin(result.login || null);
      if (result.state === "ready") {
        finish();
        return;
      }
      if (result.state === "error") setError(result.error || "It could not be started.");
      setPhase(result.state);
    } catch (connectError) {
      setError(connectError.message);
      setPhase("error");
    }
  }, [executor, finish]);

  // Watch the sign-in the CLI is running, and close as soon as it has worked.
  useEffect(() => {
    if (phase !== "signing_in") return undefined;
    let stopped = false;
    const timer = setInterval(async () => {
      let next;
      try {
        next = await api.externalAgentLogin(executor);
      } catch {
        return; /* a dropped poll is not a failed sign-in; the next one retries */
      }
      if (stopped) return;
      setLogin(next);
      if (next.running) return;
      if (next.status?.available) {
        finish();
        return;
      }
      setError(next.error || "The sign-in did not complete.");
      setPhase("error");
    }, POLL_MS);
    return () => {
      stopped = true;
      clearInterval(timer);
    };
  }, [phase, executor, finish]);

  async function cancel() {
    try {
      await api.cancelExternalAgentLogin(executor);
    } catch {
      /* Closing is what was asked for; a failed cancel must not block it. */
    }
    onClose();
  }

  return (
    <Modal title={phase === "signing_in" ? `Sign in to ${label}` : `Use ${label}`} onClose={onClose} className="ca-connect">
      {phase === "connecting" ? <p role="status">Checking {label}</p> : null}

      {phase === "signing_in" ? (
        <>
          <p>
            A window with {label} has opened. Follow its steps there. Neo never sees your
            password or code. Once you are signed in, {label} can do tasks here on your own subscription.
          </p>
          <p className="ca-waiting" role="status">Waiting for {label} to say you are signed in</p>
          {login?.command ? <p>No window? Open a terminal and run <code>{login.command}</code></p> : null}
          <div className="dialog-actions">
            <button type="button" className="neo-button" onClick={cancel}>Cancel</button>
          </div>
        </>
      ) : null}

      {phase === "not_installed" ? (
        <p>
          {label} is not on this computer, so there is nothing to sign in to yet. Install it, then
          open Settings, Coding apps again. Neo runs the copy on this computer and signs in as you.
        </p>
      ) : null}

      {phase === "error" ? (
        <>
          <div className="neo-error" role="alert">{error}</div>
          <div className="dialog-actions">
            <button type="button" className="neo-button primary" onClick={connect}>Try again</button>
          </div>
        </>
      ) : null}

      {engine?.notes?.length ? (
        <>
          <p>{label} runs under its own permissions:</p>
          <ul>{engine.notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </>
      ) : null}
    </Modal>
  );
}
