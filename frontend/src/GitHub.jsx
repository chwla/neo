import { useEffect, useState } from "react";
import { api } from "./api.js";

const emptyForm = () => ({ name: "", owner: "", repo: "", token: "" });

export default function GitHub({ onClose }) {
  const [connections, setConnections] = useState([]);
  const [items, setItems] = useState([]);
  const [operations, setOperations] = useState([]);
  const [message, setMessage] = useState("");
  const [form, setForm] = useState(emptyForm);
  const [number, setNumber] = useState("");
  const [tokens, setTokens] = useState({});
  const load = () => Promise.all([
    api.githubConnections(), api.githubItems(), api.githubOperations(),
  ]).then(([a, b, c]) => {
    setConnections(a.connections || []);
    setItems(b.items || []);
    setOperations(c.operations || []);
  });
  useEffect(() => { load().catch(e => setMessage(e.message)); }, []);

  async function create(event) {
    event.preventDefault();
    try {
      await api.createGithubConnection(form);
      setForm(emptyForm());
      await load();
    } catch (e) { setMessage(e.message); }
  }
  async function reconnect(event, id) {
    event.preventDefault();
    try {
      await api.updateGithubConnection(id, { token: tokens[id] });
      setTokens(current => ({ ...current, [id]: "" }));
      setMessage("Connection token saved for this profile.");
      await load();
    } catch (e) { setMessage(e.message); }
  }
  async function action(work) {
    try {
      const result = await work();
      setMessage(result.operation?.error || "Operation recorded safely.");
      await load();
    } catch (e) { setMessage(e.message); }
  }
  return <section className="settings-section">
    <p className="dialog-caption">Bring in issues and pull requests from a repository you choose.</p>
    <p className="task-help">Your access token is encrypted for this profile and is never displayed after saving. Choose a token with read access to the repository you want to import.</p>
    <form onSubmit={create}>
      <label>Name<input value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} required /></label>
      <label>Owner<input value={form.owner} onChange={e => setForm({ ...form, owner: e.target.value })} required /></label>
      <label>Repository<input value={form.repo} onChange={e => setForm({ ...form, repo: e.target.value })} required /></label>
      <label>Access token<input type="password" autoComplete="new-password" value={form.token} onChange={e => setForm({ ...form, token: e.target.value })} required /></label>
      <button className="neo-button">Add connection</button>
    </form>
    {connections.map(c => <div key={c.id} className="agent-run-card">
      <strong>{c.name}</strong> · {c.owner}/{c.repo}
      {!c.credential_configured && <p>Reconnect this connection with an access token for this profile. Older environment references are no longer used.</p>}
      <form onSubmit={event => reconnect(event, c.id)}>
        <label>Replace access token for {c.name}<input type="password" autoComplete="new-password" value={tokens[c.id] || ""} onChange={e => setTokens(current => ({ ...current, [c.id]: e.target.value }))} required /></label>
        <button className="neo-button">Save token</button>
      </form>
      <div>
        <button disabled={!c.credential_configured} onClick={() => action(() => api.githubHealth(c.id))}>Health</button>
        <input aria-label={`Import number for ${c.name}`} value={number} onChange={e => setNumber(e.target.value)} placeholder="Issue / PR #" />
        <button disabled={!number || !c.credential_configured} onClick={() => action(() => api.importGithubIssue(c.id, number))}>Import issue</button>
        <button disabled={!number || !c.credential_configured} onClick={() => action(() => api.importGithubPr(c.id, number))}>Import PR</button>
      </div>
    </div>)}
    <h3>Imported items</h3>
    {items.length ? null : <p>Nothing imported yet.</p>}
    {items.map(i => <div key={i.id}><strong>{i.item_type} #{i.github_number}</strong> · {i.title}
      {i.item_type === "issue" && !i.imported_task_id ? <button onClick={() => action(() => api.githubCreateTask(i.id))}>Create task</button> : null}
    </div>)}
    <h3>History</h3>
    {operations.length ? null : <p>Nothing done yet.</p>}
    {operations.map(o => <div key={o.id}>{o.operation_type} · {o.status}{o.error ? ` · ${o.error}` : ""}</div>)}
    {message ? <p className="settings-status">{message}</p> : null}
  </section>;
}
