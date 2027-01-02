import { useEffect, useState } from "react";
import { createPortal } from "react-dom";

import { api } from "./api.js";

/** The end of Neo, for a Neo that no terminal runs. */
export default function QuitNeo() {
  const [there, setThere] = useState(false);
  const [sure, setSure] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [closed, setClosed] = useState(false);
  useEffect(() => {
    let over = false;
    api.desk().then((state) => { if (!over) setThere(state.there); }).catch(() => { /* no icon */ });
    return () => { over = true; };
  }, []);
  const quit = async () => {
    setBusy(true);
    try {
      await api.deskQuit();
      setClosed(true);
    } catch (caught) {
      setError(caught.message || String(caught));
      setBusy(false);
    }
  };
  if (closed) {
    return createPortal(
      <div className="neo-closed" role="alert">
        <strong>Neo is closed</strong>
        <p>Open it again from your apps. You can close this page.</p>
      </div>, document.body,
    );
  }
  if (!there) return null;
  return (
    <div className="stg-row">
      <div className="stg-row-text">
        <strong>Quit Neo</strong>
        <p role="status">
          {sure ? "Everything Neo is doing right now stops too."
            : "Closing the browser leaves Neo running. This ends it. Open it again from your apps."}
        </p>
        {error ? <p className="stg-problem" role="alert">{error}</p> : null}
      </div>
      <div className="stg-row-control">
        {sure ? (
          <>
            <button type="button" className="neo-button" disabled={busy} onClick={() => setSure(false)}>Keep it open</button>
            <button type="button" className="neo-button primary" disabled={busy} onClick={quit}>Quit now</button>
          </>
        ) : <button type="button" className="neo-button" onClick={() => setSure(true)}>Quit Neo</button>}
      </div>
    </div>
  );
}
