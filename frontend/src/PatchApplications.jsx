import { useCallback, useEffect, useState } from "react";

import { api } from "./api.js";
import { ended, testsRunIn } from "./TestRunner.jsx";
import "./workspace.css";

const MADE = {
  applied: ["changed", "good"], validated: ["not made yet", "warn"], rolled_back: ["taken back", "warn"], failed: ["not made", "danger"],
  rejected: ["not made", "danger"], apply_failed_rollback_failed: ["only partly made", "danger"],
};
const made = (status) => MADE[status] || [String(status || "").replaceAll("_", " "), ""];

export default function PatchApplications({ fileId = null, taskId = null, projectId = null, agentRunId = null, artifactId = null, repoId = null, refreshKey = 0 }) {
  const [items, setItems] = useState([]);
  const [selected, setSelected] = useState(null);
  const [access, setAccess] = useState("");
  const [tests, setTests] = useState([]);
  const [testId, setTestId] = useState("");
  const [testRun, setTestRun] = useState(null);
  const [busy, setBusy] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    if (!fileId && !taskId && !projectId && !agentRunId && !artifactId) return;
    const data = await api.patchApplications({ fileId, taskId, projectId, agentRunId, artifactId });
    setItems(await Promise.all((data.applications || []).map(async (item) => {
      try { return { ...item, title: (await api.artifact(item.artifact_id)).artifact.title }; }
      catch { return { ...item, title: "A change" }; }
    })));
  }, [fileId, taskId, projectId, agentRunId, artifactId, refreshKey]);
  useEffect(() => { load().catch((err) => setError(err.message)); }, [load]);
  useEffect(() => {
    setAccess(""); setTests([]); setTestId("");
    if (!repoId) return undefined;
    let still = true;
    Promise.all([api.repo(repoId), api.testCommands(repoId)]).then(([repo, commands]) => {
      if (!still) return;
      const ready = (commands.commands || []).filter((item) => item.enabled);
      setAccess(repo.repo.access); setTests(ready); setTestId(ready[0]?.id || "");
    }).catch((err) => still && setError(err.message));
    return () => { still = false; };
  }, [repoId]);

  async function doing(what, work) {
    setBusy(what); setNotice(""); setError("");
    try { await work(); } catch (err) { setError(err.message); } finally { setBusy(""); }
  }
  const open = (item) => doing("open", async () => {
    const data = await api.patchApplication(item.id);
    const runs = await api.testRuns({ patchApplicationId: item.id, limit: 1 });
    setSelected({ ...data.application, title: item.title }); setTestRun(runs.runs?.[0] || null);
  });
  async function runTests() {
    let isolation;
    try { isolation = await api.commandIsolation(); }
    catch (err) { setError(err.message); return; }
    // As on the Tests tab: without a sandbox they run with the whole account, and the person says so.
    const bare = !isolation.available;
    const where = bare ? `${isolation.exposure}\n\n${testsRunIn(access)}` : testsRunIn(access);
    if (!window.confirm(`${where}\n\nRun them?`)) return;
    await doing("tests", async () => setTestRun((await api.runTestCommand(testId, {
      confirm: true, acknowledge_unsandboxed: bare, patch_application_id: selected.id,
      task_id: selected.task_id || null, agent_run_id: selected.agent_run_id || null,
    })).run));
  }
  async function keepPoint() {
    if (!window.confirm("Keep a point to go back to after this change? It is made in Neo's copy, and your own folder stays as it is.")) return;
    await doing("point", async () => {
      await api.createGitCheckpoint(repoId, {
        title: `After ${selected.title}`, message: testRun ? `Test result: ${testRun.status}.` : null,
        task_id: selected.task_id || null, agent_run_id: selected.agent_run_id || null,
        patch_application_id: selected.id, test_run_id: testRun?.id || null,
      });
      setNotice("Point created after this change.");
    });
  }

  return (
    <section className="ws-section ws-after">
      <div className="ws-section-head"><h3 className="ws-section-title">Changes made</h3></div>
      {items.length ? (
        <div className="ws-tiles">
          {items.map((item) => (
            <button className="ws-tile" type="button" key={item.id} aria-expanded={selected?.id === item.id} onClick={() => (selected?.id === item.id ? setSelected(null) : open(item))}>
              <strong>{item.title}</strong>
              <span className={made(item.status)[1]}>{made(item.status)[0]}</span>
              <span>{new Date(item.applied_at || item.created_at).toLocaleString()}</span>
            </button>
          ))}
        </div>
      ) : <p className="ws-empty-line">No changes made yet.</p>}

      {selected && (
        <div className="ws-opened">
          <div className="ws-section-head">
            <h4 className="ws-section-title">{selected.title}: {made(selected.status)[0]}</h4>
            <button className="ws-action" type="button" onClick={() => setSelected(null)}>Close</button>
          </div>
          {selected.error && <div className="ws-error">{selected.error}</div>}
          {selected.files?.length ? (
            <div className="ws-tiles">
              {selected.files.map((file) => (
                <div className="ws-tile" key={file.id}>
                  <strong>{file.relative_path}</strong>
                  {file.change_type === "create" && <span>new file</span>}
                  <span className={made(file.status)[1]}>{made(file.status)[0]}</span>
                  {file.error && <span className="danger">{file.error}</span>}
                </div>
              ))}
            </div>
          ) : (
            <div className="ws-two">
              <figure className="ws-part"><figcaption>Before</figcaption><pre className="ws-pre ws-output">{selected.original_content}</pre></figure>
              <figure className="ws-part"><figcaption>After</figcaption><pre className="ws-pre ws-output">{selected.new_content || "The change was not made."}</pre></figure>
            </div>
          )}
          <p className="ws-links">
            <a className="ws-link" href={api.patchApplicationDownloadUrl(selected.id, "original")}>Download the file before</a>
            {selected.new_content && <a className="ws-link" href={api.patchApplicationDownloadUrl(selected.id, "current")}>Download the file after</a>}
            <a className="ws-link" href={api.patchApplicationDownloadUrl(selected.id)}>Download everything about it</a>
          </p>
          {repoId && access && (tests.length ? (
            <div className="ws-attach">
              <select value={testId} onChange={(event) => setTestId(event.target.value)} aria-label="Tests">
                {tests.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
              </select>
              <button className="neo-button" type="button" disabled={Boolean(busy) || !testId} onClick={runTests}>{busy === "tests" ? "Running…" : "Run these tests"}</button>
            </div>
          ) : <p className="ws-empty-line">To try this change, add tests to the folder under Repositories.</p>)}
          {testRun && <p className="ws-facts"><span>{testRun.name}: <span className={ended(testRun.status)[1]}>{ended(testRun.status)[0]}</span></span></p>}
          {repoId && access === "managed" && selected.status === "applied" && (
            <button className="neo-button" type="button" disabled={Boolean(busy)} onClick={keepPoint}>{busy === "point" ? "Keeping it…" : "Keep a point to go back to"}</button>
          )}
        </div>
      )}
      {error && <div className="ws-error" role="alert">{error}</div>}
      {notice && <div className="ws-notice" role="status">{notice}</div>}
    </section>
  );
}
