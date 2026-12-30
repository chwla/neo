import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { HowOften, PauseRow, Places, Unnamed, WhatWasDone, WhoMay } from "./ComputerControl.jsx";

const SAFE = [
  "Neo asks before it uses an app, and you can allow it for one task or for good. Only a chat set to do it without asking skips this question.",
  "It asks every single time before it sends, deletes, buys, installs or changes a setting.",
  "It never types passwords, codes or card numbers, and never uses banking or password apps.",
  "A sign on the screen shows when Neo is at work. Press Stop on it, or Esc twice, to end it.",
  "If you are using the app Neo needs, or typing when it wants to open one, Neo waits until you are done.",
  "With an AI that runs on this computer, nothing an app shows leaves it. An online AI, Claude Code or Codex sees your apps only if you allow it above.",
];

// Linux has no sign of Neo's own, and no key that ends it.
const LINUX_SIGN = "A notification shows when Neo is at work. Press Stop on it to end it.";

/** Whether Neo may use the apps on this computer, and what the system still has to allow. */
export default function ComputerSettings() {
  const [state, setState] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // The Mac was asked from here, so an unchanged answer may need the hint below.
  const [asked, setAsked] = useState(false);
  const turn = useRef(0);

  // The latest question wins: an answer that was overtaken is dropped.
  const settle = useCallback(async (question) => {
    const mine = ++turn.current;
    try {
      const next = await question();
      if (mine === turn.current) {
        setState(next);
        setError("");
      }
      return true;
    } catch (caught) {
      if (mine === turn.current) setError(caught.message || String(caught));
      return false;
    }
  }, []);

  useEffect(() => {
    settle(api.computer);
    return () => { turn.current += 1; };
  }, [settle]);

  // The person flips the system's own switch in another window, so look again until it is on.
  const waiting = Boolean(state?.enabled && (!state.control || (state.words && !state.pictures)));
  useEffect(() => {
    if (!waiting || busy) return undefined;
    const timer = setInterval(() => {
      if (!document.hidden) settle(api.computer);
    }, 2000);
    return () => clearInterval(timer);
  }, [busy, settle, waiting]);

  async function act(question) {
    setBusy(true);
    const done = await settle(question);
    setBusy(false);
    return done;
  }

  const on = Boolean(state?.enabled);
  const choose = (choice) => act(() => api.computerChoose(choice));
  return (
    <div className="stg-block">
      <div className="stg-row">
        <div className="stg-row-text">
          <label htmlFor="computer-on">Let Neo use this computer</label>
          <p>
            Ask in any chat for something in one of your apps. Neo opens the app, reads what it
            shows, presses buttons and types for you.
          </p>
        </div>
        <div className="stg-row-control">
          <input
            id="computer-on"
            className="stg-switch"
            type="checkbox"
            role="switch"
            checked={on}
            disabled={busy || !state?.supported}
            onChange={(event) => {
              const enabled = event.target.checked;
              act(() => api.computerEnable(enabled));
            }}
          />
        </div>
      </div>
      {on ? <PauseRow state={state} busy={busy} onChoose={choose} /> : null}
      {state && !state.supported ? <p className="stg-note" role="status">{state.reason}</p> : null}
      {on && state.system === "mac" ? (
        <div className="stg-row">
          <div className="stg-row-text">
            <strong>{state.control ? "Your Mac allows it" : "Your Mac has to allow it too"}</strong>
            <p role="status">
              {state.control
                ? "Neo Helper is switched on under Accessibility in System Settings."
                : "Press the button, choose Open System Settings, and switch on Neo Helper in the "
                  + "list. This page notices by itself."}
            </p>
          </div>
          {state.control ? null : (
            <div className="stg-row-control">
              <button type="button" className="neo-button primary" disabled={busy} onClick={() => {
                setAsked(true);
                act(() => api.computerAsk("control"));
              }}>
                Ask my Mac
              </button>
            </div>
          )}
        </div>
      ) : null}
      {on && state.system === "mac" && asked && !state.control ? (
        <>
          <div className="stg-row">
            <div className="stg-row-text">
              <strong>If your Mac does not ask</strong>
              <p>
                From macOS 27.3 on you add Neo Helper yourself. In System Settings, open
                Privacy &amp; Security, then System &amp; App Protection Override, and add it
                there. You find it in your home folder, under Library, Application Support, Neo.
              </p>
            </div>
          </div>
          <div className="stg-row">
            <div className="stg-row-text">
              <strong>If it is switched on and this page does not change</strong>
              <p>
                Your Mac is holding on to an older copy. Select Neo Helper where you switched it on,
                remove it with the minus button, and press Ask my Mac again.
              </p>
            </div>
          </div>
        </>
      ) : null}
      {on && state.system === "linux" ? (
        <div className="stg-row">
          <div className="stg-row-text">
            <strong>
              {state.control ? "Your apps describe themselves" : "Let apps describe themselves"}
            </strong>
            <p role="status">
              {state.control
                ? "Neo can read them. An app that was open before you switched this on may have to "
                  + "be closed and opened again."
                : "Neo reads apps through the accessibility service of your desktop, which is "
                  + "switched off."}
            </p>
            {state.control && state.keys === false ? (
              <p>
                Your desktop uses Wayland, which lets no app press keys in another. Neo works with
                buttons, menus and text fields there, and says when something needs a key.
              </p>
            ) : null}
          </div>
          {state.control ? null : (
            <div className="stg-row-control">
              <button type="button" className="neo-button primary" disabled={busy}
                onClick={() => act(() => api.computerAsk("control"))}>
                Switch it on
              </button>
            </div>
          )}
        </div>
      ) : null}
      {on && state.system === "windows" ? (
        <p className="stg-note">
          Windows lets no other app use a program that runs as administrator, so Neo cannot either.
        </p>
      ) : null}
      {error || (on && state.reason) ? (
        <p className="neo-error" role="alert">{error || state.reason}</p>
      ) : null}
      {on ? (
        <>
          <WhoMay state={state} busy={busy} onChoose={choose} />
          <Places state={state} busy={busy} onRule={(place) => act(() => api.computerPlace(place))} />
          <HowOften state={state} busy={busy} onChoose={choose} />
          {state.system === "mac" ? (
            <Unnamed state={state} busy={busy} onChoose={choose} onAsk={() => act(() => api.computerAsk("pictures"))} />
          ) : null}
        </>
      ) : null}
      {state?.supported ? <WhatWasDone state={state} busy={busy} onChoose={choose} /> : null}
      <section className="stg-group" aria-label="How it stays safe">
        <h4 className="stg-group-title">How it stays safe</h4>
        <ul className="computer-safe">
          {SAFE.map((line) => (
            <li key={line}>
              {state?.system === "linux" && line.startsWith("A sign on") ? LINUX_SIGN : line}
            </li>
          ))}
        </ul>
      </section>
    </div>
  );
}
