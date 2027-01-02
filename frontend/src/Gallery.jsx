import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "./api.js";
import FeatureNotice from "./FeatureNotice.jsx";
import { looksWith, PictureQueue, usePictureQueue } from "./GalleryQueue.jsx";
import ImageLightbox from "./ImageLightbox.jsx";
import Icon from "./WorkspaceIcon.jsx";
import { useCommandHandlers } from "./keys/useCommands.js";
import { isPicture } from "./pictures.js";
import "./gallery.css";

const STATUS_LABEL = {
  pending: "Waiting",
  ready: "Described",
  stopped: "Stopped",
  failed: "Not described",
  skipped: "Skipped",
};

const ORIGIN_LABEL = {
  paste: "From a chat",
  chat_attachment: "From a chat",
  upload: "Added by you",
  generated: "Made by Neo",
};

const APPEARED_LABEL = { user: "In your message", assistant: "In Neo's answer" };

const SORTS = {
  recent: { label: "Newest first", compare: (a, b) => key(b.created_at) - key(a.created_at) },
  oldest: { label: "Oldest first", compare: (a, b) => key(a.created_at) - key(b.created_at) },
  name: {
    label: "By name",
    compare: (a, b) => (a.title || "Untitled").localeCompare(b.title || "Untitled"),
  },
};

function key(iso) {
  const value = Date.parse(iso || "");
  return Number.isNaN(value) ? 0 : value;
}

function shortDate(iso) {
  if (!iso) return "";
  const value = new Date(iso);
  if (Number.isNaN(value.getTime())) return "";
  return value.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function relativeDate(iso) {
  const time = key(iso);
  if (!time) return "";
  const diff = Date.now() - time;
  const day = 86400000;
  const ago = (count, unit) => `${count} ${unit}${count === 1 ? "" : "s"} ago`;
  if (diff < 3600000) return ago(Math.max(1, Math.floor(diff / 60000)), "minute");
  if (diff < day) return ago(Math.floor(diff / 3600000), "hour");
  if (diff < 7 * day) return ago(Math.floor(diff / day), "day");
  return shortDate(iso);
}

function dimensions(item) {
  if (!item?.width || !item?.height) return "";
  return `${item.width} × ${item.height}`;
}

/** A connection fault is stored in the words of the program that met it, which help nobody here. */
function problemOf(text) {
  return /Max retries|ConnectionPool|ConnectionError|Errno|Traceback/.test(text)
    ? "Neo could not reach the model that describes pictures. Try again when it is running."
    : text;
}

/**
 * Everything Neo has seen, searchable by what was in it.
 *
 * The images get the whole width. A gallery whose pictures live in a 320px
 * sidebar is a list with thumbnails, not a gallery -- so the grid is the page,
 * what Neo knows about one image is a panel beside it, and the image itself
 * opens full-bleed with the arrow keys walking the grid underneath.
 *
 * The search box is not a filter over filenames -- it posts to the ranker, which
 * fuses the transcribed text, the description, when the image was seen and which
 * conversation it appeared in. So "last week" and "approval button" in one line
 * do what the user means, and the window it resolved is shown back to them.
 */
export default function Gallery({ onOpenChat, onOpenAiSettings, initialItemId = null }) {
  const [items, setItems] = useState([]);
  const [total, setTotal] = useState(0);
  /* A request is only ever in flight where effects run, so a static render
     is not loading -- it simply has nothing, and should say so. */
  const [loading, setLoading] = useState(() => typeof window !== "undefined");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const [typed, setTyped] = useState("");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("");
  const [origin, setOrigin] = useState("");
  const [tag, setTag] = useState("");
  const [pinnedOnly, setPinnedOnly] = useState(false);
  const [sort, setSort] = useState("recent");
  const [compact, setCompact] = useState(false);
  const [window_, setWindow] = useState(null);

  const [selectedId, setSelectedId] = useState(initialItemId);
  const [detail, setDetail] = useState(null);
  const [appearances, setAppearances] = useState([]);
  const [draft, setDraft] = useState(null);
  const [zoomed, setZoomed] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [showOcr, setShowOcr] = useState(false);
  const [dropping, setDropping] = useState(false);

  const fileInput = useRef(null);
  const searchInput = useRef(null);
  const gridRef = useRef(null);
  const newest = useRef(0);
  const [queue, askQueue] = usePictureQueue();

  /* Every keystroke used to post to the ranker. Let the typing settle first. */
  useEffect(() => {
    const handle = setTimeout(() => setQuery(typed.trim()), 220);
    return () => clearTimeout(handle);
  }, [typed]);

  const load = useCallback(async (quietly = false) => {
    /* Descriptions arrive by themselves, so a listing can be on its way when a filter
       changes: only the newest one is shown. */
    const turn = (newest.current += 1);
    const old = () => turn !== newest.current;
    if (!quietly) setLoading(true);
    try {
      if (!query) {
        const data = await api.galleryList({
          status: status || undefined,
          origin: origin || undefined,
          tags: tag ? [tag] : [],
          pinned: pinnedOnly ? true : undefined,
          limit: 200,
        });
        if (old()) return;
        setItems(data.items || []);
        setTotal(data.total ?? (data.items || []).length);
        setWindow(null);
        return;
      }
      const data = await api.searchGallery({ query, limit: 80, tags: tag ? [tag] : [] });
      if (old()) return;
      let hits = (data.results || []).map((hit) => hit.item);
      if (status) hits = hits.filter((item) => item.description_status === status);
      if (origin) hits = hits.filter((item) => item.origin === origin);
      if (pinnedOnly) hits = hits.filter((item) => item.pinned);
      setItems(hits);
      setTotal(hits.length);
      setWindow(data.window || null);
    } finally {
      if (!old()) setLoading(false);
    }
  }, [origin, pinnedOnly, query, status, tag]);

  useEffect(() => {
    load().catch((err) => setError(err.message));
  }, [load]);

  const open = useCallback(async (itemId) => {
    setSelectedId(itemId);
    setError("");
    setDraft(null);
    setConfirming(false);
    setShowOcr(false);
    try {
      const data = await api.galleryItem(itemId);
      setDetail(data.item);
      setAppearances(data.appearances || []);
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => {
    if (initialItemId) open(initialItemId);
  }, [initialItemId, open]);

  /* Show each description as it arrives. A search is left alone until the last one:
     repeating it for every picture would keep the search model busy too. */
  const moved = queue ? `${queue.done} ${queue.total} ${queue.stopped} ${queue.failed} ${queue.state === "idle"}` : "";
  const seen = useRef("");
  useEffect(() => {
    const first = !seen.current;
    seen.current = moved;
    if (!moved || first) return;
    if (!query || queue.state === "idle") load(true).catch(() => {});
    if (selectedId) {
      api.galleryItem(selectedId).then(
        ({ item }) => setDetail((shown) => (shown?.id === item.id ? item : shown)),
        () => {},
      );
    }
  }, [moved]); // eslint-disable-line react-hooks/exhaustive-deps -- only when the queue moves

  /* Search hits arrive pre-ranked; only a plain listing is ours to order. */
  const ordered = useMemo(
    () => (query ? items : [...items].sort(SORTS[sort].compare)),
    [items, query, sort],
  );

  /* Facets describe the whole collection, so they are read only from a listing
     that the facet itself is not narrowing. Computed from `items` unconditionally,
     picking a tag would leave the tag bar showing just that tag, and picking an
     origin would collapse the menu to the one option already chosen. */
  const [tags, setTags] = useState([]);
  useEffect(() => {
    if (tag) return;
    const counts = new Map();
    for (const item of items) {
      for (const name of item.tags || []) counts.set(name, (counts.get(name) || 0) + 1);
    }
    setTags([...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, 12));
  }, [items, tag]);

  const [origins, setOrigins] = useState([]);
  useEffect(() => {
    if (origin) return;
    setOrigins([...new Set(items.map((item) => item.origin).filter(Boolean))].sort());
  }, [items, origin]);

  const index = ordered.findIndex((item) => item.id === selectedId);
  const filtered = Boolean(query || status || origin || tag || pinnedOnly);

  const step = useCallback(
    (delta) => {
      if (!ordered.length) return;
      const from = index < 0 ? (delta > 0 ? -1 : 0) : index;
      const next = Math.min(ordered.length - 1, Math.max(0, from + delta));
      if (ordered[next]) open(ordered[next].id);
    },
    [index, open, ordered],
  );

  /* Arrow keys walk the grid, Enter opens the image, Escape steps back out.
     Deliberately still a listener of its own rather than commands: this is
     widget navigation that depends on the live column count and on which image
     is selected, and making it globally rebindable would buy nothing. Searching
     is a command, though -- see below -- and blurring on Escape is the engine's
     job now, on every screen alike. */
  useEffect(() => {
    function onKeyDown(event) {
      /* While the lightbox is up it owns the keyboard: it steps with the arrows
         and closes on Escape through the modal stack. Handling either here as
         well would move the selection twice per press. */
      if (zoomed) return;
      const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(event.target?.tagName || "");
      if (event.key === "Escape") {
        if (!typing && selectedId) setSelectedId(null);
        return;
      }
      if (typing) return;
      const columns = gridRef.current?.dataset.columns ? Number(gridRef.current.dataset.columns) : 1;
      if (event.key === "ArrowRight") { event.preventDefault(); step(1); }
      else if (event.key === "ArrowLeft") { event.preventDefault(); step(-1); }
      else if (event.key === "ArrowDown") { event.preventDefault(); step(columns); }
      else if (event.key === "ArrowUp") { event.preventDefault(); step(-columns); }
      else if (event.key === "Enter" && selectedId) { event.preventDefault(); setZoomed(true); }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [selectedId, step, zoomed]);

  useCommandHandlers({
    "gallery.focusSearch": () => {
      if (!searchInput.current) return false;
      searchInput.current.focus();
      return true;
    },
  });

  /* Track the real column count so ArrowDown lands a row below, not n items on. */
  useEffect(() => {
    const grid = gridRef.current;
    if (!grid || typeof ResizeObserver === "undefined") return undefined;
    const measure = () => {
      const columns = window.getComputedStyle(grid).gridTemplateColumns.split(" ").length;
      grid.dataset.columns = String(Math.max(1, columns));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(grid);
    return () => observer.disconnect();
  }, [ordered.length]);

  async function ingest(files) {
    const images = files.filter(isPicture);
    if (!images.length) {
      if (files.length) setError("The gallery is for pictures. Attach other files in a chat.");
      return;
    }
    setBusy(true);
    setError("");
    const refused = [];
    try {
      for (const file of images) {
        try {
          await api.uploadGalleryImage(file, { origin: "upload" });
        } catch (err) { // the others come in all the same
          refused.push(images.length > 1 ? `${file.name}: ${err.message}` : err.message);
        }
      }
      if (refused.length) setError(refused.join(" "));
      await load();
      await askQueue();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
      if (fileInput.current) fileInput.current.value = "";
    }
  }

  async function mutate(work) {
    setBusy(true);
    setError("");
    try {
      await work();
    } catch (err) {
      setError(err.message);
    } finally {
      setBusy(false);
    }
  }

  const togglePin = (item) =>
    mutate(async () => {
      const data = await api.updateGalleryItem(item.id, { pinned: !item.pinned });
      if (detail?.id === item.id) setDetail(data.item);
      setItems((current) =>
        current.map((entry) => (entry.id === item.id ? { ...entry, pinned: data.item.pinned } : entry)),
      );
    });

  const save = () =>
    mutate(async () => {
      const data = await api.updateGalleryItem(detail.id, {
        title: draft.title,
        caption: draft.caption,
        alt_text: draft.alt_text,
        tags: draft.tags.split(",").map((entry) => entry.trim().toLowerCase()).filter(Boolean),
      });
      setDetail(data.item);
      setDraft(null);
      await load();
    });

  const remove = (purge) =>
    mutate(async () => {
      await api.deleteGalleryItem(detail.id, { purge });
      setSelectedId(null);
      setDetail(null);
      setAppearances([]);
      setConfirming(false);
      await load();
    });

  const describe = (call) =>
    mutate(async () => {
      const { item } = await call(detail.id);
      setDetail((shown) => (shown?.id === item.id ? item : shown));
      setItems((current) => current.map((entry) => (entry.id === item.id ? item : entry)));
      await askQueue();
    });

  const stateOf = (item) => (item.description_status === "pending" && queue?.now === item.id
    ? "Describing"
    : STATUS_LABEL[item.description_status] || item.description_status);

  function clearFilters() {
    setTyped("");
    setQuery("");
    setStatus("");
    setOrigin("");
    setTag("");
    setPinnedOnly(false);
  }

  const selected = selectedId && detail?.id === selectedId ? detail : null;
  // Nothing here at all: the page is its first step, and that step is the one button.
  const bare = !loading && !filtered && ordered.length === 0;

  return (
    <div className={`gal ${selected ? "has-panel" : ""}`.trim()}>
      <div
        className={`gal-main ${dropping ? "is-dropping" : ""}`.trim()}
        onDragOver={(event) => { event.preventDefault(); setDropping(true); }}
        onDragLeave={(event) => { if (event.currentTarget === event.target) setDropping(false); }}
        onDrop={(event) => {
          event.preventDefault();
          setDropping(false);
          ingest(Array.from(event.dataTransfer.files || []));
        }}
      >
        <header className="gal-head">
          <div className="gal-top">
            <h1>Gallery</h1>
            {bare ? null : (
              <p role="status">
                {loading ? "Loading" : `${total} picture${total === 1 ? "" : "s"}${filtered ? " found" : ""}`}
              </p>
            )}
            <input ref={fileInput} type="file" accept="image/*,.heic,.heif" multiple hidden
              onChange={(event) => ingest(Array.from(event.target.files || []))} />
            {bare ? null : (
              /* While a picture's words are being changed, Save is the main button. */
              <button className={`neo-button${draft ? "" : " primary"}`} type="button" disabled={busy}
                onClick={() => fileInput.current?.click()}>
                <Icon name="plus" />
                Add pictures
              </button>
            )}
          </div>

          <div className="gal-tools">
            <div className="gal-search">
              <Icon name="search" />
              <input
                ref={searchInput}
                value={typed}
                onChange={(event) => setTyped(event.target.value)}
                placeholder="What was in it? For example: red bicycle last week"
                aria-label="Search the gallery"
              />
              {typed ? (
                <button className="gal-icon" type="button" onClick={() => setTyped("")} aria-label="Clear search">
                  <Icon name="close" />
                </button>
              ) : (
                <kbd>/</kbd>
              )}
            </div>

            {bare ? null : (
              <>
                <select value={status} onChange={(event) => setStatus(event.target.value)} aria-label="Description state">
                  <option value="">Described or not</option>
                  <option value="ready">Described</option>
                  <option value="pending">Waiting</option>
                  <option value="stopped">Stopped</option>
                  <option value="failed">Not described</option>
                </select>
                {origins.length > 1 && (
                  <select value={origin} onChange={(event) => setOrigin(event.target.value)} aria-label="Where it came from">
                    <option value="">From anywhere</option>
                    {origins.map((value) => (
                      <option key={value} value={value}>{ORIGIN_LABEL[value] || value}</option>
                    ))}
                  </select>
                )}
                <button
                  className="neo-button gal-pinned"
                  type="button"
                  aria-pressed={pinnedOnly}
                  onClick={() => setPinnedOnly((value) => !value)}
                >
                  <Icon name="pin" />
                  Pinned
                </button>
                <select
                  className="gal-sort"
                  value={sort}
                  onChange={(event) => setSort(event.target.value)}
                  disabled={Boolean(query)}
                  title={query ? "Search shows the best match first" : "Sort"}
                  aria-label="Sort"
                >
                  {Object.entries(SORTS).map(([value, entry]) => (
                    <option key={value} value={value}>{entry.label}</option>
                  ))}
                </select>
                <div className="gal-size" role="group" aria-label="Size of the pictures">
                  <button type="button" aria-pressed={!compact} onClick={() => setCompact(false)} aria-label="Large pictures" title="Large pictures">
                    <Icon name="grid" />
                  </button>
                  <button type="button" aria-pressed={compact} onClick={() => setCompact(true)} aria-label="Small pictures" title="Small pictures">
                    <Icon name="table" />
                  </button>
                </div>
              </>
            )}
          </div>

          {tags.length > 0 && (
            <div className="gal-tags" role="group" aria-label="Tags">
              <button type="button" aria-pressed={!tag} onClick={() => setTag("")}>
                All
              </button>
              {tags.map(([name, count]) => (
                <button
                  key={name}
                  type="button"
                  aria-pressed={tag === name}
                  onClick={() => setTag(tag === name ? "" : name)}
                >
                  {name} <small>{count}</small>
                </button>
              ))}
            </div>
          )}

          {window_ && (
            <p className="gal-window">
              Only pictures from “{window_.phrase}”: {shortDate(window_.start)} to {shortDate(window_.end)}
            </p>
          )}

          <FeatureNotice feature="pictures" onOpen={onOpenAiSettings} />
          <PictureQueue queue={queue} ask={askQueue} onError={setError} />

          {error && <div className="neo-error" role="alert">{error}</div>}
        </header>

        <div className="gal-scroll">
          {loading && ordered.length === 0 ? (
            <div className={`gal-grid ${compact ? "compact" : ""}`.trim()} aria-hidden="true">
              {Array.from({ length: 12 }, (unused, position) => (
                <div className="gal-skeleton" key={position} />
              ))}
            </div>
          ) : ordered.length === 0 ? (
            <div className={`gal-empty${filtered ? "" : " is-place"}`}>
              {filtered ? (
                <>
                  <h2>Nothing matched</h2>
                  <p>Try fewer words, or take the filters off. Search reads what was in the picture, not the name of the file.</p>
                  <button className="neo-button" type="button" onClick={clearFilters}>Clear filters</button>
                </>
              ) : (
                <>
                  <h2>No pictures yet</h2>
                  <p>Pictures you paste into a chat land here by themselves. Neo describes them, so you can find one again by what was in it.</p>
                  <button className="neo-button primary" type="button" disabled={busy} onClick={() => fileInput.current?.click()}>
                    <Icon name="plus" />
                    Add pictures
                  </button>
                  <small>You can also drop them anywhere on this page.</small>
                </>
              )}
            </div>
          ) : (
            <div ref={gridRef} className={`gal-grid ${compact ? "compact" : ""}`.trim()} role="list">
              {ordered.map((item) => (
                <div
                  key={item.id}
                  role="listitem"
                  className={`gal-card ${selectedId === item.id ? "is-active" : ""}`.trim()}
                >
                  <button
                    type="button"
                    className="gal-card-shot"
                    onClick={() => open(item.id)}
                    onDoubleClick={() => { open(item.id); setZoomed(true); }}
                    aria-label={item.title || "Picture without a name"}
                  >
                    <img
                      src={api.galleryThumbnailUrl(item.id)}
                      alt={item.alt_text || item.title || "Picture in the gallery"}
                      loading="lazy"
                    />
                    {item.description_status !== "ready" && (
                      <span className={`gal-flag ${item.description_status}`}>
                        {stateOf(item)}
                      </span>
                    )}
                  </button>
                  <button
                    type="button"
                    className={`gal-card-pin ${item.pinned ? "on" : ""}`.trim()}
                    onClick={() => togglePin(item)}
                    aria-pressed={Boolean(item.pinned)}
                    aria-label={item.pinned ? "Unpin" : "Pin"}
                    title={item.pinned ? "Unpin" : "Pin"}
                  >
                    <Icon name="pin" />
                  </button>
                  <div className="gal-card-foot">
                    <span className="gal-card-name">{item.title || "Untitled"}</span>
                    <span className="gal-card-meta">{relativeDate(item.created_at)}</span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        {dropping && (
          <div className="gal-dropzone">
            Let go to add
          </div>
        )}
      </div>

      {selected && (
        <aside className="gal-panel" aria-label="About this picture">
          <div className="gal-panel-head">
            <div className="gal-panel-nav">
              <button type="button" onClick={() => step(-1)} disabled={index <= 0} className="gal-icon" aria-label="Previous picture">
                <Icon name="back" />
              </button>
              <span>{index >= 0 ? `${index + 1} of ${ordered.length}` : ""}</span>
              <button type="button" onClick={() => step(1)} disabled={index < 0 || index >= ordered.length - 1} className="gal-icon" aria-label="Next picture">
                <Icon name="next" />
              </button>
            </div>
            <button className="gal-icon" type="button" onClick={() => setSelectedId(null)} aria-label="Close details">
              <Icon name="close" />
            </button>
          </div>

          <div className="gal-panel-body">
            <button className="gal-preview" type="button" onClick={() => setZoomed(true)} title="Open full size">
              <img
                src={api.galleryImageUrl(selected.id)}
                alt={selected.alt_text || selected.title || "Picture in the gallery"}
              />
              <span className="gal-preview-zoom"><Icon name="expand" /></span>
            </button>

            <h2 className="gal-panel-title">{selected.title || "Untitled"}</h2>
            <div className="gal-facts">
              {dimensions(selected) && <span>{dimensions(selected)}</span>}
              {selected.image_format && <span>{selected.image_format.toUpperCase()}</span>}
              <span>{ORIGIN_LABEL[selected.origin] || selected.origin}</span>
              <span>{shortDate(selected.created_at)}</span>
            </div>

            <div className="gal-panel-actions">
              {selected.description_status === "pending" ? (
                <button className="neo-button" type="button" disabled={busy} onClick={() => describe(api.cancelGalleryDescription)}>
                  Stop describing
                </button>
              ) : (
                <button className="neo-button" type="button" disabled={busy} onClick={() => describe(api.describeGalleryItem)}>
                  <Icon name="describe" />
                  {selected.description_status === "ready" ? "Describe again" : "Describe"}
                </button>
              )}
              <button
                className="neo-button"
                type="button"
                disabled={busy}
                onClick={() => togglePin(selected)}
              >
                <Icon name="pin" />
                {selected.pinned ? "Unpin" : "Pin"}
              </button>
              {!draft && (
                <button className="neo-button" type="button" onClick={() => setDraft({
                  title: selected.title || "",
                  caption: selected.caption || "",
                  alt_text: selected.alt_text || "",
                  tags: (selected.tags || []).join(", "),
                })}>
                  <Icon name="write" />
                  Edit
                </button>
              )}
            </div>

            {draft ? (
              <section className="gal-section">
                <h3>Edit</h3>
                <label className="gal-field">
                  <span>Title</span>
                  <input value={draft.title} onChange={(event) => setDraft({ ...draft, title: event.target.value })} />
                </label>
                <label className="gal-field">
                  <span>Description</span>
                  <textarea rows={5} value={draft.caption} onChange={(event) => setDraft({ ...draft, caption: event.target.value })} />
                </label>
                <label className="gal-field">
                  <span>For screen readers</span>
                  <input value={draft.alt_text} onChange={(event) => setDraft({ ...draft, alt_text: event.target.value })} />
                </label>
                <label className="gal-field">
                  <span>Tags</span>
                  <input value={draft.tags} placeholder="holiday, bicycle"
                    onChange={(event) => setDraft({ ...draft, tags: event.target.value })} />
                </label>
                <div className="gal-panel-actions">
                  <button className="neo-button primary" type="button" disabled={busy} onClick={save}>Save</button>
                  <button className="neo-button" type="button" onClick={() => setDraft(null)}>Cancel</button>
                </div>
              </section>
            ) : (
              <section className="gal-section">
                <h3>
                  Description
                  <em className={`gal-state ${selected.description_status}`}>
                    {stateOf(selected)}
                  </em>
                </h3>
                <p className="gal-caption">{selected.caption || "Not described yet."}</p>
                {selected.description_error && (
                  <p className="gal-problem">{problemOf(selected.description_error)}</p>
                )}
                {(selected.tags || []).length > 0 && (
                  <div className="gal-taglist">
                    {selected.tags.map((name) => (
                      <button key={name} type="button" className="gal-tag" onClick={() => setTag(name)}>
                        {name}
                      </button>
                    ))}
                  </div>
                )}
                {queue?.model && !queue.on_this_computer && <p className="gal-hint">{looksWith(queue)}</p>}
                {selected.user_edited && (
                  <p className="gal-hint">Edited by you. Describing again keeps your words.</p>
                )}
              </section>
            )}

            {selected.ocr_text && (
              <section className="gal-section">
                <h3>
                  Text in this picture
                  <button className="gal-link" type="button" onClick={() => setShowOcr((value) => !value)}>
                    {showOcr ? "Hide" : "Show"}
                  </button>
                </h3>
                {showOcr && <pre className="gal-ocr">{selected.ocr_text}</pre>}
              </section>
            )}

            <section className="gal-section">
              <h3>Where it was used</h3>
              {appearances.length === 0 ? (
                <p className="gal-hint">Not in a chat yet.</p>
              ) : (
                <ul className="gal-appearances">
                  {appearances.map((appearance) => (
                    <li key={appearance.id}>
                      <span>{APPEARED_LABEL[appearance.role] || appearance.role}</span>
                      <small>{shortDate(appearance.seen_at)}</small>
                      {appearance.chat_id != null && (
                        <button type="button" className="gal-link" onClick={() => onOpenChat?.(appearance.chat_id)}>
                          Open chat
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              )}
            </section>

            <section className="gal-section">
              <h3>Ask Neo about it</h3>
              <p className="gal-hint">Use its name, what was in it, or this code.</p>
              <code className="gal-id">{selected.id}</code>
            </section>
          </div>

          <div className="gal-panel-foot">
            {confirming ? (
              <>
                <p>Remove it from the gallery? The file stays in Files. Forgetting also deletes what Neo wrote about it.</p>
                <button className="neo-button" type="button" onClick={() => setConfirming(false)}>Cancel</button>
                <button className="neo-button danger" type="button" disabled={busy} onClick={() => remove(false)}>Remove</button>
                <button className="neo-button danger" type="button" disabled={busy} onClick={() => remove(true)}>Remove and forget</button>
              </>
            ) : (
              <button className="neo-button danger" type="button" onClick={() => setConfirming(true)}>
                <Icon name="trash" />
                Remove
              </button>
            )}
          </div>
        </aside>
      )}

      {zoomed && index >= 0 && (
        <ImageLightbox
          images={ordered.map((item) => ({
            id: item.id,
            title: item.title || "Untitled",
            alt: item.alt_text || item.title || "Picture in the gallery",
            meta: [dimensions(item), shortDate(item.created_at)].filter(Boolean).join(" · "),
          }))}
          index={index}
          onIndexChange={(next) => open(ordered[next].id)}
          onClose={() => setZoomed(false)}
        />
      )}
    </div>
  );
}
