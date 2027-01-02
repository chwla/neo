import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { api } from "./api.js";
import { registerModal } from "./modalStack.js";

/**
 * A page Neo wrote, shown beside the chat. It runs in a frame with an origin of its own:
 * it cannot read Neo, the chat or a sign-in, and it reaches the internet only when asked to.
 */
export default function PagePreview({ sessionId, files, latestRun, onClose }) {
  const [path, setPath] = useState(files[0]);
  const [phone, setPhone] = useState(() => window.innerWidth < 640);
  const [internet, setInternet] = useState(false);
  const [reload, setReload] = useState(0);
  const [result, setResult] = useState(null);
  const frame = useRef(null);
  const choices = result?.files || files;

  // Keep the layout width inside the frame even when the space beside the chat is smaller.
  useLayoutEffect(() => {
    const view = frame.current?.parentElement;
    if (!view || typeof ResizeObserver !== "function") return undefined;
    const fit = () => {
      const scale = Math.min(1, view.clientWidth / (phone ? 390 : 1024));
      if (scale) view.style.setProperty("--page-scale", String(scale));
    };
    fit();
    const observer = new ResizeObserver(fit);
    observer.observe(view);
    return () => observer.disconnect();
  }, [phone, result?.url]);

  useEffect(() => registerModal(onClose), [onClose]);
  useEffect(() => {
    function fromPage(event) {
      if (event.origin === "null" && event.source === frame.current?.contentWindow
          && event.data === "neo-page-escape") onClose();
    }
    window.addEventListener("message", fromPage);
    return () => window.removeEventListener("message", fromPage);
  }, [onClose]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let checking = false;
    let renewed = false;
    let url;

    async function open() {
      setResult(null);
      url = null;
      try {
        const page = await api.openPage(sessionId, path, internet, signal);
        if (signal.aborted) return;
        url = page.url;
        setResult({ ...page, check });
      } catch (error) {
        if (signal.aborted) return;
        const message = error.status === 401 ? "Sign in to see this page."
          : [404, 409].includes(error.status) ? error.message
            : "Neo could not open the page. Try reloading it.";
        setResult({ error: message });
      }
    }

    // The frame has its own origin, so a load event cannot tell us if its link expired.
    async function check() {
      if (!url || checking || document.hidden) return;
      checking = true;
      try {
        const response = await fetch(url, { method: "HEAD", credentials: "omit", signal });
        if (signal.aborted) return;
        if (response.ok) renewed = false;
        if (response.status !== 404) return;
        if (renewed) {
          url = null;
          setResult({ error: "Neo could not find the page. Try reloading it." });
          return;
        }
        renewed = true;
        await open();
      } catch {
        // The server may still be restarting.
      } finally {
        checking = false;
      }
    }

    open();
    const timer = setInterval(check, 60000);
    window.addEventListener("focus", check);
    document.addEventListener("visibilitychange", check);
    return () => {
      controller.abort();
      clearInterval(timer);
      window.removeEventListener("focus", check);
      document.removeEventListener("visibilitychange", check);
    };
  }, [sessionId, path, internet, latestRun, reload]);

  return (
    <aside className="page-preview" aria-label="Page preview">
      <header>
        {choices.length > 1 ? (
          <select aria-label="Choose a page" value={path} onChange={(event) => {
            setInternet(false);
            setPath(event.target.value);
          }}>
            {choices.map((file) => <option key={file} value={file}>{file}</option>)}
          </select>
        ) : <strong title={path}>{path.split("/").at(-1)}</strong>}
        <button type="button" className="dialog-close" aria-label="Close page" title="Close (Esc)" onClick={onClose} autoFocus>
          <svg className="system-nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18" /></svg>
        </button>
      </header>
      <div className="page-tools">
        <button type="button" className="neo-button" onClick={() => setReload((n) => n + 1)}>Reload</button>
        <div role="group" aria-label="Page width">
          <button type="button" className="neo-button" aria-pressed={!phone} onClick={() => setPhone(false)}>Desktop</button>
          <button type="button" className="neo-button" aria-pressed={phone} onClick={() => setPhone(true)}>Phone</button>
        </div>
        {result?.url && <a className="neo-button" href={result.url} target="_blank" rel="noopener noreferrer">Open in a tab</a>}
      </div>
      {result?.internet && !internet && (
        <div className="page-notice">
          <span>This page wants to load things from the internet.</span>
          <button type="button" className="neo-button" onClick={() => setInternet(true)}>Load them</button>
        </div>
      )}
      {result?.url ? (
        <div className="page-view">
          <iframe ref={frame} className={phone ? "phone" : ""} src={result.url} title={path} onLoad={result.check}
            sandbox="allow-scripts allow-forms allow-modals allow-pointer-lock" referrerPolicy="no-referrer" />
        </div>
      ) : <p role="status" className="page-notice">{result?.error || "Opening the page…"}</p>}
    </aside>
  );
}
