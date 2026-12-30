import { useEffect, useState } from "react";

import { Modal } from "./App.jsx";
import { api } from "./api.js";
import { copyText } from "./clipboard.js";
import { renderMarkdown } from "./markdown.js";

const SEEN_KEY = "neo-new-version-seen";
//: The first answers come first: nothing is asked for right after the page opened.
const REST_MS = 20_000;
const AGAIN_MS = 6 * 60 * 60 * 1000;

/** The installer's own command, for the system the page is open on. Exported for tests. */
export function updateCommand(platform = "") {
  return /win/i.test(platform)
    ? 'powershell -ExecutionPolicy Bypass -c "irm https://github.com/chwla/neo/releases/latest/download/install.ps1 | iex"'
    : "curl -LsSf https://github.com/chwla/neo/releases/latest/download/install.sh | sh";
}

function seen(version) {
  try { return localStorage.getItem(SEEN_KEY) === version; } catch { return false; }
}

function UpdateDialog({ newer, version, onClose }) {
  const command = updateCommand(navigator.userAgentData?.platform || navigator.platform);
  const [copied, setCopied] = useState("");
  return (
    <Modal title={`Neo ${newer.version}`} onClose={onClose}>
      <p>You have {version}. Your chats and settings stay as they are.</p>
      <ol className="new-version-steps">
        <li>Close Neo.</li>
        <li>
          Run this in {/^powershell/.test(command) ? "PowerShell" : "Terminal"}:
          <div className="code-block"><pre><code>{command}</code></pre>
            <button type="button" className="code-copy" data-own="1" onClick={async () => {
              setCopied(await copyText(command) ? "Copied" : "Not copied");
            }}>{copied || "Copy"}</button>
          </div>
        </li>
        <li>Start Neo again.</li>
      </ol>
      {newer.notes ? (
        <details className="new-version-notes">
          <summary>What is new</summary>
          <div className="chat-content" dangerouslySetInnerHTML={{ __html: renderMarkdown(newer.notes) }} />
        </details>
      ) : null}
      <p><a href={newer.page} target="_blank" rel="noreferrer noopener">See it on GitHub</a></p>
    </Modal>
  );
}

/**
 * One line above Settings: first the question whether Neo may look for new versions, later that
 * there is one. `ready` holds the question back until the person knows their way around.
 */
export default function NewVersion({ ready }) {
  const [state, setState] = useState(null);
  const [open, setOpen] = useState(false);
  const [hidden, setHidden] = useState(false);

  useEffect(() => {
    let live = true;
    const look = () => api.newVersion().then((said) => { if (live) setState(said); }).catch(() => {});
    const first = setTimeout(look, REST_MS);
    const later = setInterval(look, AGAIN_MS);
    return () => { live = false; clearTimeout(first); clearInterval(later); };
  }, []);

  if (!state || hidden) return null;
  if (state.looks === null) {
    if (!ready) return null;
    const answer = (looks) => {
      setHidden(!looks);
      api.lookForNewVersions(looks).then(setState).catch(() => {});
    };
    return (
      <div className="new-version" role="group" aria-label="New versions">
        <p>Look for new versions of Neo once a day? This asks GitHub and sends nothing about you.</p>
        <button type="button" className="ahead-word is-main" onClick={() => answer(true)}>Yes</button>
        <button type="button" className="ahead-word" onClick={() => answer(false)}>No</button>
      </div>
    );
  }
  if (!state.newer || seen(state.newer.version)) return null;
  return (
    <div className="new-version">
      <p>Neo {state.newer.version} is out.</p>
      <button type="button" className="ahead-word is-main" onClick={() => setOpen(true)}>Update</button>
      <button type="button" className="ahead-word" onClick={() => {
        try { localStorage.setItem(SEEN_KEY, state.newer.version); } catch { /* said again next time */ }
        setHidden(true);
      }}>Later</button>
      {open ? <UpdateDialog newer={state.newer} version={state.version} onClose={() => setOpen(false)} /> : null}
    </div>
  );
}
