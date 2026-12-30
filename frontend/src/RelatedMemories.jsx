import { useEffect, useState } from "react";

import { api } from "./api.js";
import "./workspace.css";

/** What Neo has looked up for one project or task. Nothing is shown until there is something. */
export default function RelatedMemories({ scopeType, scopeId }) {
  const [items, setItems] = useState([]);
  const [open, setOpen] = useState(null);
  useEffect(() => {
    let still = true;
    setItems([]); setOpen(null);
    if (scopeId) api.memoryScope(scopeType, scopeId).then((value) => still && setItems(value.items || [])).catch(() => {});
    return () => { still = false; };
  }, [scopeType, scopeId]);
  if (!items.length) return null;
  const words = (value) => String(value || "").replaceAll("_", " ");
  return (
    <section className="ws-section">
      <div className="ws-section-head"><h3 className="ws-section-title">What Neo knows about it</h3></div>
      <div className="ws-tiles">
        {items.slice(0, 8).map((item) => (
          <button className="ws-tile" type="button" key={item.id} aria-expanded={open === item.id} onClick={() => setOpen(open === item.id ? null : item.id)}>
            <strong>{item.title}</strong>
            <span>from {words(item.source_type)}</span>
          </button>
        ))}
      </div>
      {open && <p className="ws-help ws-opened">{items.find((item) => item.id === open)?.content_text}</p>}
    </section>
  );
}
