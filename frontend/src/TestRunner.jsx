import { useCallback, useEffect, useState } from "react";

import { api } from "./api.js";
import { asTyped, toArgv } from "./argv.js";
import Icon from "./WorkspaceIcon.jsx";

/** Where the tests run, said before they do: they are the folder's own code. */
export const testsRunIn = (access) => (access === "live"
  ? "The tests run in your own folder, and may change files there as they do when you start them yourself."
  : "The tests run in Neo's copy, and your own folder stays as it is.");

const took = (ms) => (ms == null ? null : ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`);
const NEW = { name: "", command: "python -m pytest -q", working_directory: ".", timeout_seconds: 120 };
/** How a run ended, in words and in the colour that goes with it. */
const ENDED = {
  queued: ["waiting", "warn"], running: ["running", "warn"], passed: ["passed", "good"], failed: ["did not pass", "danger"],
  timed_out: ["took too long", "warn"], cancelled: ["stopped", "warn"], interrupted: ["was cut off", "warn"], error: ["could not run", "danger"],
};
export const ended = (status) => ENDED[status] || [String(status || "").replaceAll("_", " "), ""];

export default function TestRunner({ repo, compact = false }) {
  const [commands, setCommands] = useState([]);
  const [suggestions, setSuggestions] = useState(null);
  const [runs, setRuns] = useState([]);
  const [selected, setSelected] = useState(null);
  const [form, setForm] = useState(NEW);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!repo?.id) return;
    const [commandData, runData] = await Promise.all([api.testCommands(repo.id), api.testRuns({ repoId: repo.id })]);
    setCommands(commandData.commands || []); setRuns(runData.runs || []);
  }, [repo?.id]);
  useEffect(() => { load().catch((err) => setError(err.message)); }, [load]);
  useEffect(() => { setSuggestions(null); setSelected(null); setNotice(""); setError(""); }, [repo?.id]);

  async function doing(what, work) {
    setBusy(what); setNotice(""); setError("");
    try { await work(); } catch (err) { setError(err.message); } finally { setBusy(""); }
  }
  const look = () => doing("look", async () => setSuggestions((await api.detectTestCommands(repo.id)).suggestions || []));
  const keep = (item) => doing("keep", async () => { await api.createTestCommand(repo.id, item); await load(); });
  const add = (event) => {
    event.preventDefault();
    return doing("keep", async () => {
      await api.createTestCommand(repo.id, { ...form, command: toArgv(form.command), timeout_seconds: Number(form.timeout_seconds) });
      setForm({ ...form, name: "" }); await load();
    });
  };

  async function run(item) {
    let isolation;
    try { isolation = await api.commandIsolation(); }
    catch (err) { setError(err.message); return; }
    // A test suite is the repository's own code. Without a sandbox it runs with the
    // whole account, so the warning says so and the run is acknowledged as such.
    const acknowledgeUnsandboxed = !isolation.available;
    const warning = acknowledgeUnsandboxed ? `${isolation.exposure}\n\n${testsRunIn(repo.access)}` : testsRunIn(repo.access);
    if (!window.confirm(`${warning}\n\nRun: ${asTyped(item.command)}?`)) return;
    await doing(item.id, async () => {
      const data = await api.runTestCommand(item.id, { confirm: true, acknowledge_unsandboxed: acknowledgeUnsandboxed });
      setSelected(data.run); await load();
    });
  }
  const open = (runId) => doing("open", async () => setSelected((await api.testRun(runId)).run));
  async function keepPoint() {
    if (!window.confirm("Keep a point to go back to, together with this test result? It is made in Neo's copy, and your own folder stays as it is.")) return;
    await doing("point", async () => {
      await api.createGitCheckpoint(repo.id, {
        title: `After ${selected.name}`,
        message: `Test result: ${selected.status}, exit ${selected.exit_code ?? "none"}.`,
        test_run_id: selected.id,
        patch_application_id: selected.patch_application_id || null,
      });
      setNotice("Point created, with this test result.");
    });
  }

  const known = new Set(commands.map((item) => asTyped(item.command)));
  const found = suggestions?.filter((item) => !known.has(asTyped(item.command)));
  const change = (key) => (event) => setForm({ ...form, [key]: event.target.value });
  return (
    <>
      <section className="ws-section">
        <div className="ws-section-head">
          <h3 className="ws-section-title">Tests</h3>
          <button className="ws-action" type="button" disabled={Boolean(busy)} onClick={look}>
            <Icon name="search" />
            {busy === "look" ? "Looking…" : "Look for tests"}
          </button>
        </div>
        <p className="ws-help">{testsRunIn(repo.access)} None starts by itself.</p>
        {found && !found.length && (
          <p className="ws-empty-line">{suggestions.length ? "All the tests Neo found are in the list." : "Neo found no tests in this folder."}</p>
        )}
        {(commands.length > 0 || found?.length > 0) && (
          <div className="ws-tiles">
            {commands.map((item) => (
              <div className="ws-tile" key={item.id}>
                <strong>{item.name}</strong>
                <code>{asTyped(item.command)}</code>
                <button className="neo-button" type="button" disabled={Boolean(busy) || !item.enabled} onClick={() => run(item)}>
                  {busy === item.id ? "Running…" : "Run"}
                </button>
              </div>
            ))}
            {found?.map((item) => (
              <div className="ws-tile" key={asTyped(item.command)}>
                <strong>{item.name}</strong>
                <code>{asTyped(item.command)}</code>
                <button className="ws-action" type="button" disabled={Boolean(busy)} onClick={() => keep(item)}>
                  <Icon name="plus" />
                  Add to the list
                </button>
              </div>
            ))}
          </div>
        )}
        {!compact && (
          <details className="ws-more">
            <summary>Add a test yourself</summary>
            <form onSubmit={add}>
              <div className="ws-field-row">
                <label className="ws-field"><span>Name</span><input value={form.name} onChange={change("name")} placeholder="For example: all tests" required /></label>
                <label className="ws-field"><span>Command</span><input value={form.command} onChange={change("command")} required /></label>
                <label className="ws-field"><span>Folder to run it in</span><input value={form.working_directory} onChange={change("working_directory")} required /></label>
                <label className="ws-field"><span>Stop it after, in seconds</span><input type="number" min="1" max="600" value={form.timeout_seconds} onChange={change("timeout_seconds")} /></label>
              </div>
              <button className="neo-button" type="submit" disabled={Boolean(busy)}>Add to the list</button>
            </form>
          </details>
        )}
        {error && <div className="ws-error" role="alert">{error}</div>}
        {notice && <div className="ws-notice" role="status">{notice}</div>}
      </section>

      {runs.length > 0 && (
        <section className="ws-section">
          <div className="ws-section-head"><h3 className="ws-section-title">Last runs</h3></div>
          <div className="ws-tiles">
            {runs.map((item) => {
              const [words, tone] = ended(item.status);
              return (
                <button className="ws-tile" type="button" key={item.id} onClick={() => open(item.id)}>
                  <strong>{item.name}</strong>
                  <span className={tone}>{words}</span>
                  {took(item.duration_ms) && <span>{took(item.duration_ms)}</span>}
                </button>
              );
            })}
          </div>
        </section>
      )}

      {selected && (
        <section className="ws-section">
          <div className="ws-section-head">
            <h3 className="ws-section-title">{selected.name}: {ended(selected.status)[0]}</h3>
            <button className="ws-action" type="button" onClick={() => setSelected(null)}>Close</button>
          </div>
          <p className="ws-facts">
            <span>{asTyped(selected.command)}</span>
            <span>in {selected.working_directory === "." ? "the folder itself" : selected.working_directory}</span>
            {selected.exit_code != null && <span>ended with {selected.exit_code}</span>}
            {took(selected.duration_ms) && <span>{took(selected.duration_ms)}</span>}
          </p>
          {selected.error && <div className="ws-error">{selected.error}</div>}
          <pre className="ws-pre ws-output">{[selected.stdout_text, selected.stderr_text].filter(Boolean).join("\n") || "It wrote nothing."}</pre>
          {repo.access !== "live" && (
            <button className="neo-button" type="button" disabled={Boolean(busy)} onClick={keepPoint}>Keep a point to go back to</button>
          )}
        </section>
      )}
    </>
  );
}
