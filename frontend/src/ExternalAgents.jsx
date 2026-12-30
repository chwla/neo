import { useCallback, useEffect, useState } from "react";

import { api } from "./api.js";
import ExternalAgentSetup from "./ExternalAgentSetup.jsx";
import Icon from "./WorkspaceIcon.jsx";
import "./externalAgents.css";

/**
 * Settings > Coding apps: signing in to the coding CLIs that run agent turns.
 *
 * This is where an external engine is connected, and the only place. The
 * composer's Done by picker offers a CLI once it is genuinely usable and says
 * nothing about one that is not -- an engine you have not signed in to is not a
 * choice you are declining to make, it is a task, and a task does not belong in
 * a dropdown next to three settings that take effect immediately.
 *
 * So the picker got shorter and this got written. Everything that used to
 * happen behind the pick happens here in the open: what is installed, what is
 * signed in, what is merely switched off, and one button per row for whichever
 * of those is standing in the way. Only one of them is the main button: the first
 * app that needs something, and none once an app is ready.
 *
 * The states come from `/external-agents/setup`, which probes regardless of the
 * profile switch. That matters: the listing the composer reads reports a
 * switched-off profile as "unavailable" for everything, which here would hide
 * the one fact worth showing -- that the CLI is ready and only Neo's own
 * opt-in is missing.
 */

/** Each vendor's own documented install command, verbatim. */
const INSTALL = {
  claude_code: "npm i -g @anthropic-ai/claude-code",
  codex: "npm i -g @openai/codex",
  // These two write to ~/.local/bin, which many login shells do not search.
  // Neo looks there anyway (see ExecutorSpec.extra_bin_dirs), so the command
  // shown is just the vendor's and needs no caveat attached to it.
  cursor: "curl https://cursor.com/install -fsS | bash",
  antigravity: "curl -fsSL https://antigravity.google/cli/install.sh | bash",
};

/**
 * What one engine's row is currently saying, as a token the panel branches on.
 *
 * Ordered by what has to be fixed first, because the actions are not
 * interchangeable: nothing can be signed in that is not installed, and nothing
 * runs while the profile has not opted in. `row.available` here is the *machine*
 * fact -- installed and signed in -- because this panel reads the ungated setup
 * endpoint; whether the profile allows it is the separate `enabled` argument.
 *
 * Exported because it is the whole rule of the panel and the suite renders to
 * static markup, with no way to click through the four states.
 */
export function engineState(row, enabled) {
  if (!row?.version) return "not_installed";
  if (!row?.available) return "signed_out";
  if (!enabled) return "off";
  // Installed, signed in and switched on is still not runnable. Neo refuses an
  // engine it has not checked *here*: one harmless run that confirms this exact
  // program authenticates, reads its prompt from stdin and keeps its writes where
  // it was told. Without that, a run would be a guess, so the panel asks for it
  // rather than letting the composer fail later.
  if (row?.validated === false) return "unvalidated";
  return "connected";
}

const STATE_LABEL = {
  not_installed: "Not installed",
  signed_out: "Not signed in",
  off: "Signed in, switched off",
  unvalidated: "Not checked yet",
  connected: "Ready",
};

/** The button that resolves each state, or "" where there is nothing to press. */
const STATE_ACTION = {
  not_installed: "",
  signed_out: "Sign in",
  off: "Turn on",
  unvalidated: "Run the check",
  connected: "",
};

/** The one app whose button leads: the nearest to being usable, and none once one is. */
export function leadingApp(rows, enabled) {
  const states = rows.map((row) => engineState(row, enabled));
  if (states.includes("connected")) return "";
  const first = ["unvalidated", "off", "signed_out"].map((state) => states.indexOf(state)).find((index) => index >= 0);
  return first === undefined ? "" : rows[first].id;
}

/** What each state means for the person, in a sentence or two. */
function about(row, state) {
  if (state === "not_installed") return "Neo could not find it on this computer, and cannot install it for you. The maker's own command is:";
  if (state === "signed_out") return `It is on this computer, but nobody is signed in. Neo can start ${row.name}'s own sign-in for you.`;
  if (state === "off") return "It is ready, but no chat offers it until coding apps are allowed.";
  if (state === "unvalidated") {
    return `Neo has not tried ${row.name} on this computer yet. The check runs it once, in a throwaway folder, `
      + "with a fixed instruction. Neo does not use it before it has passed.";
  }
  return `Signed in${row.auth === "subscription" ? " on your subscription" : ""}. You can pick it in a chat.`;
}

export default function ExternalAgents({ onChanged }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  // The sign-in dialog, opened on top of this one when a connect turns out to
  // need a person: a browser round trip, or a code to paste back.
  const [setup, setSetup] = useState(null);

  const load = useCallback(async (refresh = false) => {
    setLoading(true);
    setError("");
    try {
      setData(await api.externalAgentSetup(refresh));
    } catch (loadError) {
      setError(loadError.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    /* Re-probed on open, not read from the cache. Detection is cached for the
       life of the server process -- right for a CLI's version, wrong here: the
       reason someone opens this panel is usually that they just installed or
       signed in to something, and a cached "not installed" from ten minutes ago
       is the one answer that makes the panel useless. Opening it *is* the
       check, which is why there is no button asking you to ask again. */
    load(true);
  }, [load]);

  /**
   * Report the change outward as well as re-reading it here.
   *
   * The composer's engine list was loaded before this dialog opened, so without
   * this an engine signed in here would not appear in the picker until the next
   * time Agent mode was entered -- which reads exactly like the sign-in having
   * failed.
   */
  const settled = useCallback(
    async (message) => {
      setNote(message);
      await load(true);
      onChanged?.();
    },
    [load, onChanged],
  );

  async function validate(row) {
    setBusy(row.id);
    setNote("");
    setError("");
    try {
      const result = await api.validateExternalAgent(row.id);
      if (result?.validated) {
        await settled(`${row.name} passed its check and is ready to use.`);
      } else {
        setError(result?.detail || `${row.name} did not pass its check.`);
      }
    } catch (exc) {
      setError(exc?.message || `${row.name} could not be checked.`);
    } finally {
      setBusy("");
    }
  }

  async function connect(row) {
    setBusy(row.id);
    setError("");
    setNote("");
    try {
      const result = await api.connectExternalAgent(row.id);
      if (result.state === "ready") {
        await settled(`${row.name} is ready. You can pick it under Done by in the message box.`);
        return;
      }
      if (result.state === "error") {
        setError(result.error || `${row.name} could not be started.`);
        await load(true);
        return;
      }
      // signing_in, or not_installed with something to say about it.
      setSetup({ executor: row.id, name: row.name, result });
    } catch (connectError) {
      setError(connectError.message);
    } finally {
      setBusy("");
    }
  }

  async function toggle(next) {
    setBusy("__all__");
    setError("");
    setNote("");
    try {
      await api.setExternalAgentsEnabled(next);
      await settled(
        next
          ? "Coding apps are on for this profile."
          : "Coding apps are off. No chat offers them.",
      );
    } catch (toggleError) {
      setError(toggleError.message);
    } finally {
      setBusy("");
    }
  }

  const enabled = Boolean(data?.enabled);
  const executors = data?.executors || [];

  const leading = leadingApp(executors, enabled);

  // A section of the Settings window, which supplies the frame and the way out.
  // The sign-in dialog below still opens on top of it as a dialog of its own.
  return (
    <div className="ca">
      <p className="ca-lead">
        Apps such as Claude Code and Codex can do tasks for you. They work in the folder chosen
        for the chat, on your own subscription. Once one is ready, you can pick it under Done by
        in the message box.
      </p>

      <div className="chat-tools-row">
        <div className="chat-tools-row-info">
          <div className="chat-tools-row-title">
            <strong>Allow coding apps</strong>
          </div>
          <p>
            Off, Neo starts none of them and no chat offers one. You stay signed in to the
            apps themselves, so they are ready when you turn it back on.
          </p>
        </div>
        <label className="chat-tools-toggle">
          <input
            type="checkbox"
            className="stg-switch"
            role="switch"
            checked={enabled}
            disabled={loading || Boolean(busy)}
            onChange={(event) => toggle(event.target.checked)}
            aria-label="Allow coding apps"
          />
        </label>
      </div>

      {note && <p className="ca-said" role="status">{note}</p>}
      {error && <div className="neo-error" role="alert">{error}</div>}
      {loading && !data ? <p className="ca-said" role="status">Checking which ones are on this computer</p> : null}

      <ul className="ca-list">
        {executors.map((row) => {
          const state = engineState(row, enabled);
          const action = STATE_ACTION[state];
          // What it reports about itself, or exactly why it was not found.
          const detail = row.version ? `Version ${row.version.match(/\d[\w.-]*/)?.[0] || row.version}` : row.reason;
          return (
            <li key={row.id}>
              <div className="ca-main">
                <strong>{row.name}</strong>
                <span className={`ca-state ${state}`}>{STATE_LABEL[state]}</span>
                <p>{about(row, state)}</p>
                {state === "not_installed" && INSTALL[row.id] ? <code>{INSTALL[row.id]}</code> : null}
                {state === "signed_out" && row.command ? <p>Or run <code>{row.command}</code> yourself.</p> : null}
                {row.notes?.length ? (
                  <details>
                    <summary><Icon name="next" />Runs under {row.name}&apos;s own permissions</summary>
                    <ul>{row.notes.map((engineNote) => <li key={engineNote}>{engineNote}</li>)}</ul>
                  </details>
                ) : null}
                {detail ? <small>{detail}</small> : null}
              </div>
              {action ? (
                <button
                  type="button"
                  className={`neo-button${row.id === leading ? " primary" : ""}`}
                  aria-label={`${action}: ${row.name}`}
                  onClick={() => (state === "unvalidated" ? validate(row) : connect(row))}
                  disabled={Boolean(busy) || loading}
                >
                  {busy === row.id ? "Working" : action}
                </button>
              ) : null}
            </li>
          );
        })}
      </ul>

      {data?.trust_boundary?.summary ? <p className="ca-foot">{data.trust_boundary.summary}</p> : null}

      {setup && (
        <ExternalAgentSetup
          executor={setup.executor}
          name={setup.name}
          initial={setup.result}
          onClose={() => setSetup(null)}
          onConnected={() => settled(`${setup.name} is signed in.`)}
        />
      )}
    </div>
  );
}
