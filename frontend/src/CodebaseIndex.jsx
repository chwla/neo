import { useCallback, useEffect, useState } from "react";

import { api } from "./api.js";
import SymbolAwareness from "./SymbolAwareness.jsx";
import Icon from "./WorkspaceIcon.jsx";

const TABS = [["symbols", "Names"], ["routes", "Web addresses"], ["dependencies", "What it uses"], ["search", "Search"]];
const EMPTY = {
  symbols: "No function or class of that name.", routes: "No web addresses in this code.",
  dependencies: "This code uses nothing Neo knows how to read.", search: "Nothing found.",
};
export const counted = (number, one, many) => `${number || 0} ${number === 1 ? one : many}`;

/** What was found in the code: its name, where it stands, what it is. */
export function CodeList({ items, onOpen }) {
  return (
    <div className="ws-tiles">
      {items.map((item, at) => (
        <button className="ws-tile" type="button" key={item.id || item.symbol_id || at} onClick={() => onOpen(item)}>
          <strong>{item.name || item.import_text || item.referenced_name || (item.method && `${item.method} ${item.path}`) || item.target_relative_path || item.relative_path}</strong>
          <span>{item.relative_path || item.source_relative_path || item.target_relative_path}{item.line_start ? `:${item.line_start}` : ""}</span>
          <span>{String(item.symbol_type || item.dependency_type || item.reference_type || item.relationship_type || item.handler || "").replaceAll("_", " ")}</span>
        </button>
      ))}
    </div>
  );
}

export function Kinds({ list, value, onChange, label }) {
  return (
    <div className="ws-kinds" role="group" aria-label={label}>
      {list.map(([key, name]) => (
        <button className="ws-action" type="button" key={key} aria-pressed={value === key} onClick={() => onChange(key)}>{name}</button>
      ))}
    </div>
  );
}

export default function CodebaseIndex({ repo, repoFiles = [], onOpenFile, compact = false }) {
  const [index, setIndex] = useState(null);
  const [tab, setTab] = useState("symbols");
  const [query, setQuery] = useState("");
  const [items, setItems] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadIndex = useCallback(async () => {
    if (!repo?.id) return;
    try { const data = await api.codeIndex(repo.id); setIndex(data.index); }
    catch (err) { if (!String(err.message).includes("not been built")) setError(err.message); else setIndex(null); }
  }, [repo?.id]);

  useEffect(() => { setIndex(null); setItems(null); setError(""); loadIndex(); }, [loadIndex]);
  useEffect(() => {
    if (!repo?.id || !index || compact) return undefined;
    let still = true;
    const words = query.trim();
    const wanted = {
      routes: async () => (await api.codeRoutes(repo.id)).routes,
      dependencies: async () => (await api.codeDependencies(repo.id)).dependencies,
      search: async () => (words ? (await api.codeSearch(repo.id, words)).results : null),
      symbols: async () => (await api.codeSymbols(repo.id, { q: words })).symbols,
    }[tab];
    const wait = setTimeout(() => {
      wanted().then((found) => still && setItems(found ?? null)).catch((err) => still && setError(err.message));
    }, words ? 200 : 0);
    return () => { still = false; clearTimeout(wait); };
  }, [compact, index, query, repo?.id, tab]);

  async function build() {
    setBusy(true); setError("");
    try { setIndex((await api.buildCodeIndex(repo.id, Boolean(index))).index); }
    catch (err) { setError(err.message); }
    finally { setBusy(false); }
  }

  const open = (item) => { if (item.file_id) onOpenFile?.(item.file_id); };
  return (
    <>
      <section className="ws-section">
        <div className="ws-section-head">
          <h3 className="ws-section-title">Index</h3>
          {index && (
            <button className="ws-action" type="button" disabled={busy} onClick={build}>
              <Icon name="refresh" />
              {busy ? "Reading the code…" : "Build it again"}
            </button>
          )}
        </div>
        {!index ? (
          <>
            <p className="ws-help">With an index, Neo finds functions, classes and web addresses by name. The files stay as they are.</p>
            <button className="neo-button primary" type="button" disabled={busy} onClick={build}>{busy ? "Reading the code…" : "Build the index"}</button>
          </>
        ) : (
          <>
            {index.status === "stale" && <p className="ws-help">The files have changed since. Build it again to find what is new.</p>}
            <p className="ws-facts">
              <span>{counted(index.indexed_file_count, "file", "files")}</span>
              <span>{counted(index.symbol_count, "name", "names")}</span>
              <span>{counted(index.route_count, "web address", "web addresses")}</span>
              {index.indexed_at && <span>built {new Date(index.indexed_at).toLocaleString()}</span>}
            </p>
          </>
        )}
        {error && <div className="ws-error" role="alert">{error}</div>}
        {index && !compact && (
          <>
            <Kinds list={TABS} value={tab} label="What to look through" onChange={(next) => { setTab(next); setItems(null); }} />
            {(tab === "symbols" || tab === "search") && (
              <div className="ws-search">
                <Icon name="search" />
                <input
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder={tab === "search" ? "What the code does, or a word in it" : "Name of a function or class"}
                  aria-label={tab === "search" ? "Search the code" : "Search the names"}
                />
              </div>
            )}
            {items && (items.length ? <CodeList items={items} onOpen={open} /> : <p className="ws-empty-line ws-none">{EMPTY[tab]}</p>)}
          </>
        )}
      </section>
      {index && <SymbolAwareness repo={repo} repoFiles={repoFiles} onOpenFile={onOpenFile} compact={compact} />}
    </>
  );
}
