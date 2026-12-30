import { useRef, useState } from "react";

import { api } from "./api.js";
import { takenIn, toTakeIn } from "./memoryList.js";

const SAVING = [
  ["by_itself", "By itself", "When you say something about yourself that will matter later, Neo keeps it and says so under its answer. It asks first about people close to you."],
  ["after_yes", "After asking me", "Neo suggests what to keep, and it waits here for your yes. What you tell it to remember is kept at once."],
  ["when_asked", "Only when I tell it to", "Neo keeps nothing unless you say so, for example “Remember that I do not eat meat.”"],
];

function Switch({ id, label, checked, disabled, onChange, children }) {
  return (
    <div className="stg-row">
      <div className="stg-row-text">
        <label htmlFor={id}>{label}</label>
        <p>{children}</p>
      </div>
      <div className="stg-row-control">
        <input
          id={id}
          className="stg-switch"
          type="checkbox"
          checked={checked}
          disabled={disabled}
          onChange={(event) => onChange(event.target.checked)}
        />
      </div>
    </div>
  );
}

function save(name, text) {
  const url = URL.createObjectURL(new Blob([text], { type: "application/json" }));
  const link = document.createElement("a");
  link.href = url;
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Memories out as a file, in from a file or a list, and all of them gone. */
function Copies({ count, waiting, refresh, reportError }) {
  const [busy, setBusy] = useState("");
  const [said, setSaid] = useState("");
  const [refused, setRefused] = useState([]);
  const [missing, setMissing] = useState([]);
  const [list, setList] = useState(null);
  const [asking, setAsking] = useState(false);
  const picker = useRef(null);

  async function run(name, work) {
    setBusy(name);
    setSaid("");
    setRefused([]);
    reportError("");
    try {
      await work();
    } catch (error) {
      reportError(error.message || String(error));
    } finally {
      setBusy("");
    }
  }

  const writeCopy = () => run("copy", async () => {
    const file = await api.exportMemory();
    save(`neo-memory-${file.written.slice(0, 10)}.json`, JSON.stringify(file, null, 2));
    setSaid("The copy is with your downloads. Anyone who has the file can read it.");
  });

  const takeIn = (text) => run("take", async () => {
    const sent = toTakeIn(text);
    if (!sent.length) throw new Error("There are no memories in this file.");
    const all = { added: 0, known: 0, refused: [], not_pinned: 0, projects: [] };
    try {
      for (const part of sent) {
        const done = await api.importMemory(part);
        all.added += done.added;
        all.known += done.known;
        all.refused.push(...done.refused);
        all.not_pinned += done.not_pinned;
        all.projects = [...new Set([...all.projects, ...done.projects])];
        setSaid(takenIn({ ...all, refused: all.refused.length }));
      }
      setList(null);
    } finally {
      setRefused(all.refused);
      setMissing(all.projects);
      await refresh();
    }
  });

  const forgetAll = () => run("forget", async () => {
    const { forgotten } = await api.forgetMemories({ everything: true });
    setAsking(false);
    setSaid(forgotten ? `${forgotten === 1 ? "1 memory is" : `${forgotten} memories are`} gone.` : "Nothing waits any more.");
    await refresh();
  });

  return (
    <section>
      <h3>Your copy</h3>
      <div className="memory-copies">
        <button className="neo-button" type="button" disabled={Boolean(busy) || !count} onClick={writeCopy}>Save a copy</button>
        <button className="neo-button" type="button" disabled={Boolean(busy)} onClick={() => picker.current?.click()}>
          {busy === "take" ? "Adding" : "Add from a file"}
        </button>
        <button className="neo-button" type="button" disabled={Boolean(busy)} aria-expanded={list !== null} onClick={() => setList(list === null ? "" : null)}>Paste a list</button>
        <button className="neo-button danger" type="button" disabled={Boolean(busy) || !(count + waiting)} onClick={() => setAsking(true)}>Forget everything</button>
        <input
          ref={picker}
          type="file"
          hidden
          accept=".json,.txt,.md,application/json,text/plain,text/markdown"
          onChange={async (event) => {
            const file = event.target.files?.[0];
            event.target.value = "";
            if (file) takeIn(await file.text());
          }}
        />
      </div>
      {list !== null && (
        <form className="memory-form" onSubmit={(event) => { event.preventDefault(); takeIn(list); }}>
          <label>
            One memory on each line, for example from another assistant
            <textarea value={list} autoFocus rows={6} onChange={(event) => setList(event.target.value)} />
          </label>
          <div className="dialog-actions">
            <button className="neo-button primary" type="submit" disabled={Boolean(busy) || !list.trim()}>Add them</button>
          </div>
        </form>
      )}
      {asking && (
        <div className="memory-sure" role="alertdialog" aria-labelledby="memory-sure">
          <p id="memory-sure">
            {count
              ? `${count === 1 ? "Forget the one memory" : `Forget all ${count} memories`}, their earlier versions and what waits for your yes?`
              : `Forget the ${waiting === 1 ? "one thing that waits" : `${waiting} things that wait`} for your yes?`}
            {" "}This can&apos;t be undone. Your chats stay as they are.
          </p>
          <div className="dialog-actions">
            <button className="neo-button danger" type="button" disabled={Boolean(busy)} onClick={forgetAll}>
              {busy === "forget" ? "Forgetting" : "Forget everything"}
            </button>
            <button className="neo-button" type="button" autoFocus disabled={Boolean(busy)} onClick={() => setAsking(false)}>Keep them</button>
          </div>
        </div>
      )}
      <p className="memory-facts" role="status">{said}</p>
      {missing.length > 0 && (
        <p className="memory-facts">
          Some belong to {missing.length === 1 ? "a project" : "projects"} you do not have here: {missing.join(", ")}.
          Make {missing.length === 1 ? "a project with that name" : "projects with those names"}, then add the file again.
        </p>
      )}
      {refused.length > 0 && (
        <details className="memory-refused">
          <summary>What was not taken</summary>
          <p>Neo keeps no passwords, codes or standing permissions, not a second answer to something it has already, and nothing whose last day has passed.</p>
          <ul>{refused.slice(0, 50).map((text, at) => <li key={at}>{text}</li>)}</ul>
        </details>
      )}
    </section>
  );
}

/** Everything the person decides about memory as a whole. */
export default function MemoryChoices({ choices, choose, count, waiting = 0, refresh, reportError }) {
  const on = Boolean(choices?.on);
  return (
    <div className="memory-choices">
      <section>
        <Switch id="memory-on" label="Remember things about me" checked={on} disabled={!choices} onChange={(next) => choose({ on: next })}>
          Neo uses what it knows to answer you better. When this is off, it saves nothing and uses nothing, and what is here
          stays until you remove it.
        </Switch>
      </section>
      <fieldset disabled={!on}>
        <legend>How Neo saves</legend>
        {SAVING.map(([key, label, text]) => (
          <label key={key} className="memory-way">
            <input type="radio" name="memory-saving" value={key} checked={choices?.saving === key} onChange={() => choose({ saving: key })} />
            <span><strong>{label}</strong> <span>{text}</span></span>
          </label>
        ))}
      </fieldset>
      <section>
        <h3>Who may read it</h3>
        <p className="memory-plain">AIs that run on this computer always may while memory is on. Nothing leaves the computer for that.</p>
        <Switch id="memory-online" label="Online AIs" checked={Boolean(choices?.share_online)} disabled={!on} onChange={(next) => choose({ share_online: next })}>
          What fits your message goes with it to the online AI you use. When this is off, it gets none of your memories.
        </Switch>
        <Switch id="memory-coding" label="Claude Code, Codex and other coding apps" checked={Boolean(choices?.share_coding_apps)} disabled={!on} onChange={(next) => choose({ share_coding_apps: next })}>
          What fits the task is told to the app that does it, and goes to the service behind it.
        </Switch>
        <p className="memory-plain">
          A memory you keep on this computer goes to neither, and nor does one that Neo recognises as private: somebody’s
          health, a home address, an account number. What you write or read in a chat is part of that chat, and always goes to the
          AI you use there.
        </p>
      </section>
      <section>
        <h3>Who looks for new memories</h3>
        <p className="memory-plain">
          An AI on this computer, if there is one that can. If not, the online AI you asked does it. That is one or more
          short extra requests, which can cost a little. It sees your message, not your memories.
        </p>
        <Switch id="memory-plan" label="Let Claude Code and Codex look too" checked={Boolean(choices?.read_with_plan)} disabled={!on} onChange={(next) => choose({ read_with_plan: next })}>
          Only for what you tell them, and only when nothing on this computer can do it. Each time uses a little of your plan.
        </Switch>
      </section>
      <Copies count={count} waiting={waiting} refresh={refresh} reportError={reportError} />
    </div>
  );
}
