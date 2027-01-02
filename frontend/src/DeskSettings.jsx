import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { keysShown } from "./smallWindow.js";

/** Whether the system still has to let Neo read what is selected, in its own words. */
export function mayNeedMac(state) {
  return Boolean(state.shortcut && state.takes_selection && state.allowed === false);
}

export function DeskRows({ state, busy, onChoose, onAsk }) {
  const mac = state.system === "mac";
  const [offered] = state.shortcuts;
  const on = Boolean(state.shortcut);
  return (
    <>
      {offered ? (
        <div className="stg-row">
          <div className="stg-row-text">
            <label htmlFor="desk-on">Ask Neo from anywhere</label>
            <p>
              Press {keysShown(state.shortcut || offered, mac)} in any app and a small Neo opens over
              it. Press it again, or Esc, and it is gone.
            </p>
            {state.problem ? <p className="stg-problem" role="alert">{state.problem}</p> : null}
          </div>
          <div className="stg-row-control">
            {on && state.shortcuts.length > 1 ? (
              <select className="stg-select stg-select-narrow" aria-label="Shortcut" value={state.shortcut} disabled={busy}
                onChange={(event) => onChoose({ shortcut: event.target.value })}>
                {state.shortcuts.map((keys) => <option key={keys} value={keys}>{keysShown(keys, mac)}</option>)}
              </select>
            ) : null}
            <input id="desk-on" className="stg-switch" type="checkbox" role="switch" checked={on} disabled={busy}
              onChange={(event) => onChoose({ shortcut: event.target.checked ? offered : "" })} />
          </div>
        </div>
      ) : (
        <div className="stg-row">
          <div className="stg-row-text">
            <strong>Ask Neo from anywhere</strong>
            <p>
              Your system gives out shortcuts itself. Open its keyboard settings, add one of your
              own, and give it the command <code>neo ask</code>. A small Neo opens over the app you
              are in.
            </p>
          </div>
        </div>
      )}
      {(on || !offered) && state.can_take ? (
        <div className="stg-row">
          <div className="stg-row-text">
            <label htmlFor="desk-takes">Take along what I have selected</label>
            <p>
              Text you have selected in the other app comes along, so you can ask about it. It is kept
              nowhere until you send your message, and then goes only to the AI that answers you.
            </p>
          </div>
          <div className="stg-row-control">
            <input id="desk-takes" className="stg-switch" type="checkbox" role="switch"
              checked={state.takes_selection} disabled={busy}
              onChange={(event) => onChoose({ takes_selection: event.target.checked })} />
          </div>
        </div>
      ) : null}
      {mac && mayNeedMac(state) ? (
        <div className="stg-row">
          <div className="stg-row-text">
            <strong>Your Mac has to allow that</strong>
            <p role="status">
              Press the button, choose Open System Settings, and switch on Neo Helper in the list.
              Until then, copy a text and paste it into the small Neo.
            </p>
          </div>
          <div className="stg-row-control">
            <button type="button" className="neo-button primary" disabled={busy} onClick={onAsk}>Ask my Mac</button>
          </div>
        </div>
      ) : null}
    </>
  );
}

/** The small window and its shortcut. Not there when a terminal runs Neo. */
export default function DeskSettings() {
  const [state, setState] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const alive = useRef(true);

  const act = useCallback(async (question) => {
    setBusy(true);
    try {
      const next = await question();
      if (alive.current) { setState(next); setError(""); }
    } catch (caught) {
      if (alive.current) setError(caught.message || String(caught));
    } finally {
      if (alive.current) setBusy(false);
    }
  }, []);
  useEffect(() => {
    alive.current = true;
    act(api.desk);
    return () => { alive.current = false; };
  }, [act]);
  // The person flips the system's own switch in another window, so look again until it is on.
  const waiting = Boolean(state?.there && mayNeedMac(state));
  useEffect(() => {
    if (!waiting || busy) return undefined;
    const timer = setInterval(() => { if (!document.hidden) act(api.desk); }, 3000);
    return () => clearInterval(timer);
  }, [act, busy, waiting]);

  if (!state?.there) return null;
  return (
    <div className="stg-block">
      <DeskRows state={state} busy={busy} onChoose={(choice) => act(() => api.deskChoose(choice))}
        onAsk={() => act(async () => { await api.computerAsk("control"); return api.desk(); })} />
      {error ? <p className="stg-note" role="alert">{error}</p> : null}
    </div>
  );
}
