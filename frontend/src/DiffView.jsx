import { useEffect, useMemo, useRef, useState } from "react";

import { placed, readChanges, writeComments } from "./changes.js";

/** A longer file is folded: most of its lines are not what somebody looks for. */
const FOLDED_FROM = 300;
//: Comments that were not used yet, by run, so closing the changes or the chat loses none.
const KEPT = new Map();

const MARK = { added: "+", removed: "\u2212", same: "" };

function Comment({ text, onKeep, onRemove, onCancel }) {
  const [draft, setDraft] = useState(text);
  const box = useRef(null);
  const keep = () => (draft.trim() ? onKeep(draft.trim()) : onRemove());
  // Clear of the message box, which stands over the end of the chat.
  useEffect(() => {
    box.current?.scrollIntoView({ block: "nearest" });
  }, []);
  return (
    <div className="diff-comment" ref={box}>
      <textarea autoFocus rows={2} maxLength={2000} value={draft} aria-label="Comment on this line"
        placeholder="What should be different here?" onChange={(event) => setDraft(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); keep(); }
          if (event.key === "Escape") { event.stopPropagation(); onCancel(); }
        }} />
      <button type="button" className="ahead-word" onClick={keep}>Keep</button>
      <button type="button" className="ahead-word" onClick={text ? onRemove : onCancel}>{text ? "Remove" : "Cancel"}</button>
    </div>
  );
}

/** Up and down go from line to line, so that one Tab passes a whole file. */
function alongLines(event) {
  const step = { ArrowDown: 1, ArrowUp: -1 }[event.key];
  if (!step || !event.target.matches(".diff-number")) return;
  const all = [...event.currentTarget.querySelectorAll(".diff-number")];
  const next = all[all.indexOf(event.target) + step];
  if (!next) return;
  event.preventDefault();
  next.focus();
}

function FileChanges({ file, comments, onComment }) {
  const [open, setOpen] = useState(file.lines.length < FOLDED_FROM);
  const [writing, setWriting] = useState(-1);
  const first = file.lines.findIndex((line) => line.kind !== "gap");
  return (
    <details className="diff-file" open={open} onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary>
        <span className="diff-path">{file.path}</span>
        {file.status === "changed" ? null : <span>{file.status}</span>}
        <span className="diff-count">
          {file.added ? <span className="is-added">+{file.added}</span> : null}
          {file.removed ? <span className="is-removed">{MARK.removed}{file.removed}</span> : null}
        </span>
      </summary>
      {open ? (
        <div className="diff-lines" onKeyDown={alongLines}>
          {file.lines.map((line, index) => {
            if (line.kind === "gap") return <div className="diff-gap" key={index} aria-hidden="true">...</div>;
            const said = comments[`${file.path}\n${index}`];
            const keep = (text) => { onComment(file.path, index, text && { path: file.path, line, text }); setWriting(-1); };
            return (
              <div key={index} className={`diff-line is-${line.kind}${said ? " is-said" : ""}`}>
                <button type="button" className="diff-number" tabIndex={index === first ? 0 : -1} title="Comment on this line"
                  aria-label={`Comment on line ${line.number}${line.kind === "same" ? "" : `, ${line.kind}`}`}
                  onClick={() => setWriting(index)}>{line.number}</button>
                <span className="diff-mark" aria-hidden="true">{MARK[line.kind]}</span>
                <code>{line.text || " "}</code>
                {writing === index ? (
                  <Comment text={said?.text || ""} onKeep={keep} onRemove={() => keep(null)} onCancel={() => setWriting(-1)} />
                ) : said ? (
                  <button type="button" className="diff-said" onClick={() => setWriting(index)}>{said.text}</button>
                ) : null}
              </div>
            );
          })}
        </div>
      ) : null}
    </details>
  );
}

/**
 * What a run changed, file by file. A click on a line's number comments on it, and the
 * comments go into the message box together, where they can still be read before sending.
 */
export default function DiffView({ patch, runId = "", onClose, onUseComments }) {
  const files = useMemo(() => readChanges(patch), [patch]);
  const [{ at: comments, off }, setComments] = useState(() => {
    const kept = KEPT.get(runId) || {}, now = placed(files, kept);
    return { at: now.at, off: now.off.map((key) => kept[key]) };
  });
  if (!patch) return null;
  const all = [...off, ...files.flatMap((file) => file.lines.map((_, index) => comments[`${file.path}\n${index}`]).filter(Boolean))];

  function change(at, rest = off) {
    KEPT.set(runId, { ...at, ...Object.fromEntries(rest.map((said, index) => [`${said.path}\nwas ${index}`, said])) });
    setComments({ at, off: rest });
  }
  function comment(path, index, said) {
    const { [`${path}\n${index}`]: _, ...rest } = comments;
    change(said ? { ...rest, [`${path}\n${index}`]: said } : rest);
  }

  return (
    <section className="agent-diff" aria-label="Changes">
      <div className="agent-diff-head">
        <span>Changes</span>
        {onClose ? <button type="button" onClick={onClose} aria-label="Close the changes">×</button> : null}
      </div>
      {off.map((said, index) => (
        // eslint-disable-next-line react/no-array-index-key -- two can be the same
        <div className="diff-off" key={index}>
          <span>Your comment on a line that is different now, in {said.path}:</span>
          <code>{said.line.text || " "}</code>
          <p>{said.text}</p>
          <button type="button" onClick={() => change(comments, off.filter((one) => one !== said))}>Remove</button>
        </div>
      ))}
      {files.length ? files.map((file) => (
        <FileChanges key={file.path} file={file} comments={comments} onComment={comment} />
      )) : <pre className="agent-diff-body">{patch}</pre>}
      {files.length && onUseComments ? (
        <div className="diff-end">
          {all.length ? (
            <button type="button" className="neo-button" onClick={() => { if (onUseComments(writeComments(all))) change({}, []); }}>
              {all.length === 1 ? "Put the comment into my message" : `Put ${all.length} comments into my message`}
            </button>
          ) : <small>To say what should be different, click a line number.</small>}
        </div>
      ) : null}
    </section>
  );
}
