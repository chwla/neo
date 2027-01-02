import { useMemo, useState } from "react";
import {
  formatDuration,
  formatMessageTime,
  formatResponseKind,
  formatTokens,
  renderStreamingHtml,
} from "./chatPresentation.js";
import { COPY_FAILED_MESSAGE, copyText } from "./clipboard.js";
import DiffView from "./DiffView.jsx";
import { MessageActionsMenu } from "./MessageActionsMenu.jsx";

const TERMINAL = new Set(["completed", "failed", "cancelled", "interrupted"]);
//: The agent is mid-step in these. `waiting_approval` is deliberately not one of
//: them: the run is open but the agent is waiting on you, so the composer offers
//: send rather than stop, exactly as chat does between answers.
const WORKING = new Set(["queued", "running"]);

const STATUS_WORDS = { ok: "Done", completed: "Done", error: "Did not work", failed: "Did not work", denied: "Not allowed", proposed: "Asking you", running: "Working" };

function statusLabel(status) {
  const words = String(status || "").replace(/_/g, " ");
  return STATUS_WORDS[status] || words.charAt(0).toUpperCase() + words.slice(1);
}

/** What a tool is called, as words: "read_file" is "Read file". */
function toolLabel(name) {
  return name?.startsWith("computer_") ? "Your computer" : statusLabel(name);
}

/** What a step was about: its own words, or the thing it was given to work on. */
function stepSubject({ name, summary, arguments: given }) {
  if (summary) return summary;
  const action = name?.startsWith("computer_") ? statusLabel(name.slice(9)) : "";
  return [action, Object.values(given || {}).find((value) => typeof value === "string")].filter(Boolean).join(" ");
}

/** How a step went, as a shape as well as a colour. */
function Mark({ tone }) {
  const paths = { ok: "m3 8.5 3.4 3.4L13 4.8", bad: "m4 4 8 8M12 4l-8 8", warn: "M8 3v6M8 12.4v.1", todo: "M8 2.5a5.5 5.5 0 1 0 0 11 5.5 5.5 0 0 0 0-11z" };
  return (
    <span className={`agent-mark ${tone}`} aria-hidden="true">
      {paths[tone] ? <svg viewBox="0 0 16 16"><path d={paths[tone]} /></svg> : null}
    </span>
  );
}

/** Whether the line above already says all the step was given: one thing, word for word. */
export function saidAlready({ summary, arguments: given }) {
  const values = Object.values(given || {});
  if (values.length !== 1) return values.length === 0;
  return typeof values[0] === "string" && values[0].length > 2 && (summary || "").includes(values[0]);
}

/** How a run ended, for the ones that need a word. "Unverified" is no proof that it is done. */
export const ENDINGS = {
  unverified_complete: "Neo did not check the result",
  incomplete: "This may not be finished",
  blocked: "Neo could not go on",
  failed: "This did not work",
  budget_exhausted: "Stopped before it was done",
  interrupted: "Stopped before it was done",
};

/**
 * The model narrates in passages. One bubble for each would shred what it says
 * across a dozen bubbles, so consecutive text runs are merged and only
 * a tool call breaks the run -- which is what the chat transcript would look
 * like if the agent were answering there.
 */
function groupEntries(entries) {
  const grouped = [];
  for (const entry of entries) {
    const previous = grouped[grouped.length - 1];
    if (entry.kind === "text" && previous?.kind === "text") {
      // Two turns merged into one bubble cost the sum of both, and the model
      // that answered last is the one the bubble is showing. The id stays the
      // first chunk's: it is the bubble's React key, and taking each new chunk's
      // would remount the bubble on every chunk -- re-parsing it from scratch and
      // closing a menu someone had open on it.
      grouped[grouped.length - 1] = {
        ...previous,
        ...entry,
        id: previous.id,
        // Every one is a finished passage, so the next begins a paragraph of its own
        // unless it brings a space along.
        content: previous.content + (/\s$/.test(previous.content) || /^\s/.test(entry.content) ? "" : "\n\n") + entry.content,
        total_tokens: (previous.total_tokens || 0) + (entry.total_tokens || 0) || undefined,
        duration_ms: (previous.duration_ms || 0) + (entry.duration_ms || 0) || undefined,
      };
      continue;
    }
    grouped.push(entry);
  }
  return grouped;
}

const EXECUTOR_NAMES = {
  claude_code: "Claude Code",
  codex: "Codex",
  cursor: "Cursor",
  antigravity: "Antigravity",
  neo: "Neo",
};

/**
 * Who to name as the author of an assistant turn.
 *
 * A turn that ran on Claude Code is signed "Claude Code", in the same slot
 * every other reply signs "Neo". It used to be signed "Neo" with a pill above
 * the bubble correcting that -- which is two names for one turn, the wrong one
 * of them in the place a reader actually looks for the author.
 */
export function senderName(executor) {
  if (!executor || executor === "neo") return "Neo";
  return EXECUTOR_NAMES[executor] || executor;
}


function lastAssistantEntry(steps) {
  for (let index = steps.length - 1; index >= 0; index -= 1) {
    if (steps[index].kind === "text" && steps[index].content?.trim()) return steps[index];
  }
  return null;
}

/**
 * One stored tool call as the trace's entry.
 *
 * A finished run reopened in a chat has no live events to replay -- the log was
 * consumed while it ran -- so its trace is rebuilt from the audit rows instead.
 * They carry the same fields the events did, under the store's column names.
 */
function entryFromToolCall(row) {
  return {
    kind: "tool",
    id: row.call_id || row.id,
    name: row.tool_name || row.name,
    arguments: row.arguments,
    status: row.status,
    content: row.content,
    error: row.error,
    duration_ms: row.duration_ms,
  };
}

/**
 * What to draw for one run: whatever is streaming, or what was recorded.
 *
 * Live wins because a run still going is replayed from its first event, so the
 * stream is the complete picture whenever it has anything at all. The stored
 * calls are the first paint of a run nobody watched finish.
 */
function traceEntries(run, liveEntries) {
  if (liveEntries?.length) return groupEntries(liveEntries);
  const calls = (run?.tool_calls || []).map((row) => ({ ...entryFromToolCall(row), at: row.created_at }));
  const said = (run?.said || []).map((row) => ({ ...row, kind: "user", id: `said-${row.created_at}`, at: row.created_at }));
  return said.length ? [...calls, ...said].sort((a, b) => String(a.at).localeCompare(String(b.at))) : calls;
}

function AgentBubble({ role, text, html, markdown, entry, onCopy, extraActions, sender = "Neo" }) {
  const isUser = role === "user";
  // Rendered here, once per change of its own text: the bubble keeps its id as
  // chunks merge in (see groupEntries), so only the one still growing re-renders.
  // Uncached, because a growing bubble is a new prefix every chunk.
  const markdownHtml = useMemo(() => (markdown == null ? null : renderStreamingHtml(markdown)), [markdown]);
  const renderedHtml = html ?? markdownHtml;
  const sentAt = formatMessageTime(entry?.created_at);
  const metadataItems = isUser
    ? []
    : [formatResponseKind(entry || {}), formatTokens(entry || {}), formatDuration(entry?.duration_ms)]
      .filter(Boolean);
  const body = text ?? "";
  const [copyFailed, setCopyFailed] = useState(false);

  return (
    <article className={`neo-chat-message ${isUser ? "user" : "assistant"}`}>
      <div className="message-stack">
        <span className={isUser || sender === "Neo" ? "sr-only" : "message-sender"}>{isUser ? "You" : sender}</span>
        <div className="message-bubble">
          {renderedHtml ? (
            /* Escaped by the Markdown renderer before any tag is emitted. */
            <div className="chat-content" dangerouslySetInnerHTML={{ __html: renderedHtml }} />
          ) : (
            <div className="chat-content">{body}</div>
          )}
          <div className="message-footer">
            {sentAt ? <time className="message-time">{sentAt}</time> : null}
            {metadataItems.length > 0 ? (
              <span className="message-meta">
                {metadataItems.map((item) => <span key={item}>{item}</span>)}
              </span>
            ) : null}
            <MessageActionsMenu label={isUser ? "Message actions" : "Response actions"}>
              <button
                type="button"
                onClick={async () => setCopyFailed((await onCopy?.(entry?.content ?? body)) === false)}
              >
                Copy
              </button>
              {extraActions}
            </MessageActionsMenu>
            {copyFailed ? <span className="copy-failed" role="status">{COPY_FAILED_MESSAGE}</span> : null}
          </div>
        </div>
      </div>
    </article>
  );
}

/** The same waiting bubble chat shows, so a working agent reads the same way. */
function AgentWorkingBubble({ sender = "Neo", statusText }) {
  return (
    <article className="neo-chat-message assistant thinking">
      <div className="message-stack">
        <span className={sender === "Neo" ? "sr-only" : "message-sender"}>{sender}</span>
        <div className="message-bubble pending-message-bubble">
          <div className="pending-message-header">
            <span role="status">{statusText || `${sender} is working`}</span>
          </div>
        </div>
      </div>
    </article>
  );
}

/** What a file step would write, as lines; anything it does not know is shown as it came. */
function Given({ name, args, summary, className }) {
  const { path, content, old_string: before, new_string: after, replace_all: all, complete_task: _, ...rest } = args || {};
  const edits = name === "edit_file" && typeof before === "string" && typeof after === "string";
  const writes = name === "write_file" && typeof content === "string";
  if (!path || Object.keys(rest).length || !(edits || writes) || (writes && (before ?? after ?? all) !== undefined) || (edits && content !== undefined)) {
    return <pre className={className}>{JSON.stringify(args, null, 2)}</pre>;
  }
  const lines = [...(edits ? before.split("\n").map((text) => ["removed", text]) : []), ...(edits ? after : content).split("\n").map((text) => ["added", text])];
  return (
    <>
      {(summary || "").includes(path) ? null : <p className="agent-approval-note">{path}</p>}
      <div className={`${className} given-lines`}>
        {lines.map(([kind, text], index) => (
          <div key={index} className={`diff-line is-${kind}`}>
            <span className="diff-mark">{kind === "added" ? "+" : "\u2212"}</span>
            <code>{text || " "}</code>
          </div>
        ))}
      </div>
      {all ? <p className="agent-approval-note">Everywhere in the file.</p> : null}
      {writes ? <p className="agent-approval-note">This becomes the whole file.</p> : null}
    </>
  );
}

function ToolCard({ event }) {
  const [open, setOpen] = useState(false);
  const failed = event.status === "error" || event.status === "denied";
  const running = !event.status || event.status === "running";
  const tone = failed ? "bad" : event.status === "proposed" ? "warn" : running ? "live" : "ok";
  return (
    <div className={`agent-tool-card ${tone}`}>
      <button type="button" className="agent-tool-head" aria-expanded={open} onClick={() => setOpen((value) => !value)}>
        <Mark tone={tone} />
        <span className="agent-tool-name">{toolLabel(event.name)}</span>
        <span className="agent-tool-summary">{stepSubject(event)}</span>
        <span className={`agent-tool-status ${tone}`}>{statusLabel(event.status || "running")}</span>
        {event.duration_ms ? <span className="agent-tool-time">{formatDuration(event.duration_ms)}</span> : null}
      </button>
      {open ? (
        <div className="agent-tool-body">
          {event.arguments ? <Given name={event.name} args={event.arguments} summary={stepSubject(event)} className="agent-tool-args" /> : null}
          {event.content ? <pre className="agent-tool-output">{event.content}</pre> : null}
          {event.error ? <div className="agent-tool-error">{event.error}</div> : null}
        </div>
      ) : null}
    </div>
  );
}

const CHECKABLE = new Set([
  "write_file", "edit_file", "delete_file", "create_directory", "run_command", "run_tests",
  "deliver_changes", "create_checkpoint",
]);

/** For a step in one of the person's own apps: what it is, in words, and nothing else. */
function ComputerApproval({ approval, busy, onDecide }) {
  const [always, setAlways] = useState(false);
  return (
    <div className="agent-approval" role="alertdialog" aria-label="Neo asks first">
      <div className="agent-approval-head">
        <strong>Neo asks first</strong>
      </div>
      <div className="agent-approval-summary">{approval.summary || "Use an app"}</div>
      <p className="agent-approval-reason">{approval.reason}</p>
      {approval.grantable ? (
        <label className="agent-approval-always">
          <input type="checkbox" checked={always} disabled={busy} onChange={(event) => setAlways(event.target.checked)} />
          <span>Do not ask again for this app or website</span>
        </label>
      ) : null}
      <div className="agent-approval-actions">
        {approval.grantable ? (
          <button type="button" className="neo-button primary" disabled={busy} onClick={() => onDecide(always ? "allow_place" : "allow_always")}>
            {always ? "Always allow" : "Allow for this task"}
          </button>
        ) : null}
        <button
          type="button"
          className={approval.grantable ? "neo-button" : "neo-button primary"}
          disabled={busy}
          onClick={() => onDecide("allow_once")}
        >
          {approval.grantable ? "Only this step" : "Yes, do it"}
        </button>
        <button type="button" className="neo-button" disabled={busy} onClick={() => onDecide("reject")}>
          No
        </button>
      </div>
      {approval.grantable ? (
        <p className="agent-approval-note">
          Neo still asks each time before it sends, deletes, buys or changes something.
        </p>
      ) : null}
    </div>
  );
}

function ApprovalCard(props) {
  // A question still coming in names its tool as the event does, a stored one as the row does.
  return (props.approval.tool_name || props.approval.name || "").startsWith("computer_")
    ? <ComputerApproval {...props} />
    : <ToolApproval {...props} />;
}

/** The steps one yes can cover for a whole task (``FILE_CHANGES`` in permissions.py). */
const FILE_CHANGES = new Set(["write_file", "edit_file", "delete_file", "create_directory"]);

function ToolApproval({ approval, busy, onDecide }) {
  const [folder, setFolder] = useState("");
  const only = folder.trim();
  const perTask = approval.grantable && FILE_CHANGES.has(approval.tool_name || approval.name);

  return (
    <div className="agent-approval" role="alertdialog" aria-label="Neo asks first">
      <div className="agent-approval-head">
        <strong>Neo asks first</strong>
      </div>
      <div className="agent-approval-summary">{approval.summary || toolLabel(approval.tool_name)}</div>
      <p className="agent-approval-reason">{approval.reason}</p>
      {saidAlready(approval) ? null : <Given name={approval.tool_name || approval.name} args={approval.arguments} summary={approval.summary} className="agent-approval-args" />}
      <div className="agent-approval-actions">
        <button type="button" className="neo-button primary" disabled={busy} onClick={() => onDecide("allow_once")}>
          Allow once
        </button>
        {perTask ? (
          <button type="button" className="neo-button" disabled={busy} onClick={() => onDecide("allow_always", { kind: "files", value: only })}>
            Allow all file changes in this task
          </button>
        ) : null}
        <button type="button" className="neo-button" disabled={busy} onClick={() => onDecide("reject")}>
          No
        </button>
      </div>
      {perTask ? (
        <>
          <p className="agent-approval-note">
            All file changes means changing, creating and deleting files in {only || "this project"} until the task ends, and nothing else.
          </p>
          <label className="agent-approval-scope">
            <span>Only in this folder, if you like</span>
            <input value={folder} placeholder="the whole project" onChange={(event) => setFolder(event.target.value)} />
          </label>
        </>
      ) : (
        <p className="agent-approval-note">
          Neo asks about this one every time.
        </p>
      )}
    </div>
  );
}

function TodoPanel({ items }) {
  if (!items?.length) return null;
  const done = items.filter((item) => item.status === "completed").length;
  return (
    <aside className="agent-todo" aria-label="Agent checklist">
      <div className="agent-todo-head">
        Checklist <span>{done} of {items.length} done</span>
      </div>
      <ul>
        {items.map((item, index) => (
          <li key={`${item.title}-${index}`} className={`agent-todo-item ${item.status}`}>
            <Mark tone={item.status === "completed" ? "ok" : item.status === "in_progress" ? "live" : "todo"} />
            {item.title}
          </li>
        ))}
      </ul>
    </aside>
  );
}

/**
 * One streamed event as the transcript's entry.
 *
 * The whole event is kept, not just its prose: `created_at` stamps the bubble
 * and the turn's provider, model, token count and duration are what its footer
 * shows. Keeping only `content` here is what left the agent's messages bare.
 */
function entryFromEvent(event) {
  if (event.type === "chunk" && event.content) return { ...event, kind: "text", id: event.seq };
  if (event.type === "tool.call") return { ...event, kind: "tool", id: event.call_id };
  // What the person added while it worked, at the step before which it was read.
  if (event.type === "user.said") return { ...event, kind: "user", id: `said-${event.seq ?? event.created_at}` };
  // A chain hands work from one engine to the next inside a single turn. The
  // divider is the only thing that makes that visible, and it rides the same
  // event stream as everything else rather than needing a second channel.
  if (event.type === "step.started") {
    return { ...event, kind: "step", id: `step-${event.index ?? event.seq}` };
  }
  return null;
}

/** Names the engine that produced a turn, so a long session stays legible. */
/**
 * A cost the CLI actually reported, never one inferred.
 *
 * `undefined`/`null` means the engine does not report cost (Codex), and must
 * render nothing at all -- a "$0.00" there would read as "this was free" rather
 * than "unknown". A genuine sub-cent charge gets "<$0.01" for the same reason:
 * rounding a real cost down to zero tells the same lie.
 */
function formatCost(value) {
  if (typeof value !== "number" || Number.isNaN(value)) return null;
  if (value === 0) return "$0.00";
  return value < 0.01 ? "<$0.01" : `$${value.toFixed(2)}`;
}

/**
 * What an external run reported that the turn row does not already store.
 *
 * These join the ordinary message footer -- beside the model, the duration and
 * the tokens every reply carries -- rather than standing in a badge of their
 * own. Tokens and duration are deliberately absent here: the turn row stores
 * both and the footer already prints them, and a second, slightly different
 * token count beside the first is worse than none.
 *
 * Each fact still appears only where the engine genuinely reported it, so this
 * never implies a measurement that was not taken: Codex reports no cost, and
 * nothing here invents one.
 */
export function executorFacts(executor, meta) {
  if (!executor || executor === "neo") return [];
  const facts = [];
  const cost = formatCost(meta?.total_cost_usd);
  if (cost) facts.push(cost);
  if (meta?.num_turns) facts.push(`${meta.num_turns} turns`);
  return facts;
}

/** "handed to Codex", drawn between two stretches of work in one turn. */
function StepDivider({ event }) {
  const name = event.name || EXECUTOR_NAMES[event.executor] || event.executor;
  const label = event.index > 0 ? `Handed to ${name}` : name;
  return (
    <div className="agent-step-divider" role="separator">
      <span className="agent-step-arrow" aria-hidden="true">→</span>
      <span className="agent-step-name">{label}</span>
      {event.role ? <span className="agent-step-role">{event.role}</span> : null}
    </div>
  );
}

/**
 * What the agent did, drawn inside the conversation that asked for it.
 *
 * This is the working, not the result: the answer is the anchor message's own
 * bubble, rendered by the chat transcript like any other reply. Keeping the two
 * apart is what lets a finished run read as one turn -- an answer with its trace
 * folded away -- while a running one shows every step as it happens.
 *
 * A run in flight is expanded because watching is the point; a finished one
 * collapses, because by then the steps are how the answer was reached rather
 * than what the reader came for.
 */
/** `reply` is what the message under it says: a reason that stands there is not said twice. */
export default function AgentTurn({ run, entries, traceOpen, busy, onDecide, patch, onClosePatch, onUseComments, reply }) {
  const session = run?.session;
  if (!session) return null;
  const active = !TERMINAL.has(session.status);
  const working = WORKING.has(session.status);
  const approval = run?.pending_approval || null;
  const steps = traceEntries(run, entries);
  // While the run is live its closing narration is the only answer there is --
  // the anchor row is still empty -- so the trace shows it. Once finished, the
  // answer moved onto the row and showing it here too would print it twice.
  const answer = active ? null : lastAssistantEntry(steps);
  const traceSteps = answer ? steps.filter((entry) => entry !== answer) : steps;
  const showSteps = active || traceOpen;
  // Part of the conversation, so they stay when the steps are folded away.
  const said = showSteps ? [] : steps.filter((entry) => entry.kind === "user");
  // Files and commands can be checked, and a run that changed some without a check says so.
  // An answer, a note or a step in an app cannot, and calling those unverified only alarms.
  const used = steps.filter((entry) => entry.kind === "tool");
  const onlyApps = used.length > 0 && used.every((entry) => entry.name?.startsWith("computer_"));
  const byEngine = Boolean(session.executor && session.executor !== "neo");
  const uncheckedWork = byEngine ? !onlyApps : used.some((entry) => CHECKABLE.has(entry.name));
  const outcome = !active && (session.stop_reason === "unverified_complete"
    ? uncheckedWork
    : Object.hasOwn(ENDINGS, session.stop_reason));

  // Every assistant voice inside this turn is the engine running it, named as
  // such. The turn's own answer is signed the same way by the message row that
  // holds it, so the whole turn reads in one name.
  const engine = senderName(session.executor);

  return (
    <div className={`agent-turn${active ? " is-active" : ""}`}>
      {showSteps ? (
        <div className={`agent-steps${working ? " is-working" : ""}`}>
          <span className="agent-steps-rail" aria-hidden="true" />
          {traceSteps.map((entry) => {
            if (entry.kind === "step") return <StepDivider key={entry.id} event={entry} />;
            if (entry.kind === "tool") return <ToolCard key={entry.id} event={entry} />;
            return (
              <AgentBubble
                key={entry.id}
                sender={engine}
                role={entry.kind === "user" ? "user" : "assistant"}
                markdown={entry.kind === "user" ? undefined : entry.content}
                text={entry.kind === "user" ? entry.content : undefined}
                entry={entry}
                onCopy={copyText}
              />
            );
          })}
          {working && !approval ? (
            <AgentWorkingBubble sender={engine} statusText={run.liveStatusText} />
          ) : null}
        </div>
      ) : said.map((entry) => (
        <AgentBubble key={entry.id} role="user" text={entry.content} entry={entry} onCopy={copyText} />
      ))}

      {approval ? <ApprovalCard approval={approval} busy={busy} onDecide={onDecide} /> : null}
      {outcome ? (
        <div className="agent-run-outcome" role="status">
          <strong>{ENDINGS[session.stop_reason]}</strong>
          {session.summary && session.summary.trim() !== (reply || "").trim() ? <p>{session.summary}</p> : null}
        </div>
      ) : null}
      {!active && run.order ? (
        <details className="agent-order">
          <summary>See what it said to AI assistants</summary>
          <blockquote>{run.order}</blockquote>
        </details>
      ) : null}
      {patch ? <DiffView key={session.id} runId={session.id} patch={patch} onClose={onClosePatch} onUseComments={onUseComments} /> : null}
      <TodoPanel items={session.todo} />
    </div>
  );
}

export {
  AgentBubble,
  ApprovalCard,
  formatCost,
  StepDivider,
  ToolCard,
  TodoPanel,
  entryFromEvent,
  entryFromToolCall,
  groupEntries,
  lastAssistantEntry,
  statusLabel,
  traceEntries,
  TERMINAL,
  WORKING,
};
