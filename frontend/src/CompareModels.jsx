import { Fragment, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api.js";
import Icon from "./WorkspaceIcon.jsx";
import "./compareModels.css";

/**
 * Comparing models side by side on a workload.
 *
 * Two things shape this screen.
 *
 * **It never names a winner.** There is no verdict, no ranking and no tie-break. It puts
 * the numbers next to each other and, where they disagree, says so plainly -- "A scored
 * higher, B was faster" -- and leaves the choice where it belongs. Which of those two
 * matters is a question about the reader's work, not about the models.
 *
 * **The evidence is never hidden behind the score.** Every cell opens onto the prompt
 * that was sent, what the model actually said, how each check was decided, what it cost,
 * and the settings it ran under. A score nobody can audit is a number, not a finding.
 *
 * The pure helpers below are exported because they are the parts worth testing: the suite
 * renders to static markup and cannot click anything.
 */

const REMEMBERED = "neo.compareModels.setup";

/** Marks a dropdown option that sets a model up before selecting it. */
export const ADD_PREFIX = "add:";

/** How a check result is shown beside its name. Never a number. */
export const CHECK_MARK = { passed: "✓", failed: "✗", skipped: "–" };
const CHECK_WORD = { passed: "Passed", failed: "Missed", skipped: "Not checked" };

/** The six states a cell moves through, in the words the grid shows them. */
export const CELL_STATE = {
  queued: "Waiting",
  generating: "Writing",
  evaluating: "Being checked",
  complete: "Complete",
  error: "No answer",
  cancelled: "Stopped",
};

export function readRemembered() {
  try {
    return JSON.parse(window.localStorage.getItem(REMEMBERED) || "null") || null;
  } catch {
    // A private window, or storage turned off. Starting from the defaults is fine.
    return null;
  }
}

export function remember(setup) {
  try {
    window.localStorage.setItem(REMEMBERED, JSON.stringify(setup));
  } catch {
    // Not worth surfacing: the screen still works, it just forgets between visits.
  }
}

/**
 * Whether the current choices amount to a runnable comparison, and if not, why.
 *
 * Returns the reason rather than only a boolean so the button can say what is missing
 * instead of being mysteriously disabled.
 */
export function whatIsMissing({
  selected = [],
  useCase = "",
  prompts = [],
  deterministic = true,
  judgeOn = false,
  limits = {},
}) {
  const min = limits.min_models || 2;
  const max = limits.max_models || 4;
  if (selected.length < min) {
    const short = min - selected.length;
    return `Pick ${short} more model${short === 1 ? "" : "s"}.`;
  }
  if (selected.length > max) {
    return `Neo compares up to ${max} models at a time.`;
  }
  if (selected.some((id) => !id)) {
    return "Choose a model for every slot, or remove the empty one.";
  }
  if (new Set(selected).size !== selected.length) {
    return "Two slots have the same model. A model cannot be compared with itself.";
  }
  if (useCase === "custom" && !prompts.some((item) => item.trim())) {
    return "Write at least one question you want them compared on.";
  }
  if (!deterministic && !judgeOn) {
    return "Nothing would judge the answers. Turn on the checks or the rating.";
  }
  return "";
}

/**
 * Assemble the grid the screen draws: one row per task, one cell per model.
 *
 * Built from whatever has arrived so far rather than from a finished run, which is what
 * lets the same function draw a run in progress and a finished one.
 */
export function buildGrid({ tasks = [], contenders = [], outcomes = {}, states = {} }) {
  return tasks.map((task) => ({
    task,
    // One sentence from the judge covers the whole row, so it is lifted out of the
    // cells and shown once rather than repeated under every column.
    judgeNote:
      contenders
        .map((item) => outcomes[`${item.id}::${task.id}`]?.judge_note)
        .find(Boolean) || "",
    cells: contenders.map((contender) => {
      const key = `${contender.id}::${task.id}`;
      return {
        key,
        contender,
        outcome: outcomes[key] || null,
        state: states[key] || "queued",
      };
    }),
  }));
}

/** A duration in the words a person would use. Milliseconds are never shown. */
export function saidAsTime(ms) {
  if (ms === null || ms === undefined) return "";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  const seconds = ms / 1000;
  return seconds < 10 ? `${seconds.toFixed(1)}s` : `${Math.round(seconds)}s`;
}

/** The rule-based score as a percentage, or a dash when no rule applied. */
export function saidAsScore(score) {
  return score === null || score === undefined ? "–" : `${Math.round(score * 100)}%`;
}

/** The judge's rating out of ten, or a dash. Never combined with the score above. */
export function saidAsRating(judge) {
  return judge === null || judge === undefined ? "–" : `${(judge * 10).toFixed(1)}/10`;
}

/** How long a run may take, in the roundest words that are still true. */
export function saidAsWait(seconds) {
  if (!seconds) return "";
  return seconds <= 90 ? `Usually under ${seconds} seconds.` : `Usually under ${Math.ceil(seconds / 60)} minutes.`;
}

export function progressLabel(completed, total) {
  return `${completed} / ${total} responses complete`;
}

/**
 * Say what the numbers show, without saying which model is better.
 *
 * This is the one piece of prose that touches two models at once, so it is where a
 * verdict would creep in if one were going to. It states the comparison as arithmetic --
 * who scored higher, who was quicker -- and, whenever those point at different models,
 * hands the decision back rather than resolving it. There is deliberately no tie
 * threshold: a difference of one point is reported as a difference of one point.
 */
export function describeTradeoff(summaries = []) {
  const usable = summaries.filter((item) => item.tasks_answered && !item.error);
  if (usable.length < 2) {
    return usable.length === 1
      ? "Only one model finished, so there is nothing to compare it against."
      : "No model finished enough of this to compare.";
  }

  const scored = usable.filter((item) => item.score !== null && item.score !== undefined);
  const rated = usable.filter(
    (item) => item.judge_score !== null && item.judge_score !== undefined,
  );
  const quickest = [...usable].sort((a, b) => a.median_duration_ms - b.median_duration_ms)[0];
  const name = (item) => item.contender.display_name;

  const parts = [];
  if (scored.length >= 2) {
    const ranked = [...scored].sort((a, b) => b.score - a.score);
    parts.push(
      ranked[0].score === ranked[1].score
        ? `${name(ranked[0])} and ${name(ranked[1])} scored the same on the checks (${saidAsScore(ranked[0].score)})`
        : `${name(ranked[0])} scored higher on the checks (${saidAsScore(ranked[0].score)} against ${saidAsScore(ranked[1].score)})`,
    );
  }
  if (rated.length >= 2) {
    const ranked = [...rated].sort((a, b) => b.judge_score - a.judge_score);
    if (ranked[0].judge_score !== ranked[1].judge_score) {
      parts.push(`the judge rated ${name(ranked[0])} highest (${saidAsRating(ranked[0].judge_score)})`);
    }
  }
  parts.push(
    `${name(quickest)} answered fastest (${saidAsTime(quickest.median_duration_ms)} on a typical task)`,
  );

  const sentence = `${parts.join(", and ")}.`;
  const topScorer = scored.length >= 2 ? [...scored].sort((a, b) => b.score - a.score)[0] : null;
  const disagree =
    topScorer && topScorer.contender.id !== quickest.contender.id && topScorer.score !== null;
  return disagree
    ? `${sentence} Which of those matters more depends on what you are using it for.`
    : sentence;
}

/** Which evaluation a cell actually got, in a phrase, so a dash is never a mystery. */
export function evaluationNote(outcome, { deterministic = true, judgeOn = false } = {}) {
  if (!outcome || outcome.status !== "ok") return "";
  if (outcome.evaluation === "deterministic") return "";
  if (judgeOn && (outcome.judge_score === null || outcome.judge_score === undefined)) {
    return "The judge did not rate this one.";
  }
  if (judgeOn) return "";
  return deterministic
    ? "This question has no right answer to check against. Let a model rate the answers to have it judged."
    : "The checks were switched off for this run.";
}

/**
 * Why the model list could not be loaded, in terms of what to do about it.
 *
 * A 404 here means this screen is newer than the server behind it, which is a restart
 * rather than anything the user did -- and "Not Found" on its own is a dead end.
 */
export function describeLoadFailure(message = "") {
  if (/not found/i.test(message)) {
    return "This page is newer than the Neo behind it. Restart Neo, then reload this page.";
  }
  return message || "Could not load the models.";
}

/**
 * Which models are being compared, as one dropdown per slot.
 *
 * Slots rather than a grid of toggles, because the count is the thing the user has to
 * be sure of: a comparison takes two to four, and a grid leaves that implicit until the
 * run button explains it. A slot says "this is model two of three" without a word.
 *
 * Each dropdown also offers models the machine has but Neo is not set up for. Picking
 * one sets it up and drops it straight into the slot -- adding and choosing are the same
 * gesture, because nobody adds a model here for any reason other than comparing it.
 */
/**
 * What asking for this many questions actually gets you.
 *
 * The pool holds a hundred per use case and a run draws from it at random, so this says
 * how many of the hundred are being asked. The randomness is the point: a fixed prefix
 * would mean every run asked the same handful, and a model that happened to suit those
 * would look better than it is.
 */
export function describeDepth(depth, packSize) {
  if (!packSize) {
    return `${depth} questions.`;
  }
  if (depth >= packSize) {
    return `All ${packSize} questions in this set. The steadiest reading, and the longest wait.`;
  }
  return `${depth} of ${packSize} questions, picked at random. `
    + "Each run draws a different set, and the result records which.";
}

function ModelSlots({
  candidates, discoverable, selected, onPick, onAddSlot, onRemoveSlot, adding, min, max,
}) {
  const byId = new Map(candidates.map((item) => [item.id, item]));
  const spare = candidates.filter((item) => !selected.includes(item.id));
  const canAdd = selected.length < max && (spare.length > 0 || discoverable.length > 0);

  return (
    <fieldset className="cmp-field">
      <legend>Which models</legend>
      <ol className="cmp-slots">
        {selected.map((id, index) => {
          const chosen = byId.get(id);
          return (
            // eslint-disable-next-line react/no-array-index-key -- position is the slot
            <li key={index}>
              <select
                value={id}
                aria-label={`Model ${index + 1}`}
                title={chosen?.version || ""}
                disabled={Boolean(adding)}
                onChange={(event) => onPick(index, event.target.value)}
              >
                {!chosen ? <option value="">Choose a model</option> : null}
                {candidates.map((item) => (
                  <option
                    key={item.id}
                    value={item.id}
                    // Already in another slot. Comparing a model with itself is not a
                    // comparison, so it is refused here rather than at the run button.
                    disabled={item.id !== id && selected.includes(item.id)}
                  >
                    {item.display_name}
                    {item.version ? ` (${item.version})` : ""}
                  </option>
                ))}
                {discoverable.length ? (
                  <optgroup label="On this computer, not set up yet">
                    {discoverable.map((item) => (
                      <option key={item.model} value={`add:${item.model}`}>
                        {item.display_name}
                        {item.version ? ` (${item.version})` : ""}
                      </option>
                    ))}
                  </optgroup>
                ) : null}
              </select>
              {selected.length > min ? (
                <button
                  type="button"
                  className="cmp-icon"
                  aria-label={`Remove model ${index + 1}`}
                  onClick={() => onRemoveSlot(index)}
                >
                  <Icon name="close" />
                </button>
              ) : null}
            </li>
          );
        })}
      </ol>
      {canAdd ? <button type="button" className="cmp-add" onClick={onAddSlot}><Icon name="plus" />Add a model</button> : null}
      {adding ? <p className="cmp-hint" role="status">Setting up {adding}</p> : null}
      {candidates.length < min && !discoverable.length ? (
        <p className="cmp-hint">
          {candidates.length === 1 ? "Only one model is" : "No models are"} set up, and comparing takes two.
          Get another one from Local Models and it will appear here.
        </p>
      ) : null}
    </fieldset>
  );
}

function QuestionList({ prompts, onChange, onAdd, onRemove, max }) {
  return (
    <fieldset className="cmp-field">
      <legend>Your questions</legend>
      <ol className="cmp-questions">
        {prompts.map((prompt, index) => (
          // eslint-disable-next-line react/no-array-index-key -- position is the identity
          <li key={index}>
            <textarea
              rows={2}
              value={prompt}
              aria-label={`Question ${index + 1}`}
              placeholder="Every model gets the same question"
              onChange={(event) => onChange(index, event.target.value)}
            />
            {prompts.length > 1 ? (
              <button
                type="button"
                className="cmp-icon"
                aria-label={`Remove question ${index + 1}`}
                onClick={() => onRemove(index)}
              >
                <Icon name="close" />
              </button>
            ) : null}
          </li>
        ))}
      </ol>
      {prompts.length < max ? <button type="button" className="cmp-add" onClick={onAdd}><Icon name="plus" />Add a question</button> : null}
    </fieldset>
  );
}

function Cell({ cell, onOpen, isOpen }) {
  const { outcome, state } = cell;
  if (!outcome) {
    return (
      <td role="cell" className={`cmp-cell cmp-cell-${state}`}>
        <span className="cmp-state">{CELL_STATE[state] || CELL_STATE.queued}</span>
      </td>
    );
  }
  const broken = outcome.status !== "ok";
  const checks = outcome.checks || [];
  const failed = checks.filter((check) => check.status === "failed");
  return (
    <td role="cell" className={`cmp-cell${isOpen ? " cmp-cell-open" : ""}`}>
      {/* The whole answer opens the evidence: a small "Open" button in every cell was
          a column of identical controls that said nothing. */}
      <button
        type="button"
        className="cmp-cell-button"
        aria-expanded={isOpen}
        title="How it was judged, and the whole answer"
        onClick={() => onOpen(cell)}
      >
        {broken ? (
          <span className="cmp-warn">{outcome.message || CELL_STATE[outcome.state] || CELL_STATE.error}</span>
        ) : (
          <>
            <span className="cmp-said">{(outcome.answer || "(nothing)").slice(0, 240)}</span>
            <span className="cmp-facts">
              {outcome.score !== null && outcome.score !== undefined ? <span>{saidAsScore(outcome.score)} of checks</span> : null}
              {outcome.judge_score !== null && outcome.judge_score !== undefined ? (
                <span>{saidAsRating(outcome.judge_score)}</span>
              ) : null}
              <span>{saidAsTime(outcome.duration_ms)}</span>
            </span>
            {failed.length ? (
              <span className="cmp-warn">
                Missed: {failed[0].label}
                {failed.length > 1 ? ` and ${failed.length - 1} more` : ""}
              </span>
            ) : null}
          </>
        )}
      </button>
    </td>
  );
}

/**
 * One table for the whole run: a column for each model, the figures above and every answer
 * below them. No figure is picked out as the better one: that is exactly the verdict this
 * screen refuses to give, and colour would give it without a word.
 */
function Results({ rows, contenders, summaries, judgedBy, onOpen, openKey, renderDetail }) {
  if (!rows.length) return null;
  const sums = contenders.map((item) => summaries.find((found) => found.contender.id === item.id));
  const figures = summaries.length ? [
    ["Checks passed", (sum) => <>{saidAsScore(sum.score)}{sum.checks_applied ? <small>{sum.checks_passed} of {sum.checks_applied}</small> : null}</>],
    judgedBy ? [`Rating from ${judgedBy}`, (sum) => saidAsRating(sum.judge_score)] : null,
    ["Time for a typical answer", (sum) => saidAsTime(sum.median_duration_ms)],
    ["Time to the first words", (sum) => saidAsTime(sum.median_time_to_first_token_ms) || "–"],
    ["Questions answered", (sum) => `${sum.tasks_answered} of ${sum.tasks_attempted}`],
  ].filter(Boolean) : [];
  return (
    <div className="cmp-scroll">
      <table role="table" className="cmp-table" style={{ "--cmp-models": contenders.length }}>
        <thead role="rowgroup">
          <tr role="row">
            <td role="cell" />
            {contenders.map((item) => (
              <th role="columnheader" key={item.id} scope="col">
                {item.display_name}
                {item.version ? <small>{item.version}</small> : null}
              </th>
            ))}
          </tr>
        </thead>
        {figures.length ? (
          <tbody role="rowgroup" className="cmp-figures">
            {figures.map(([label, value]) => (
              <tr role="row" key={label}>
                <th role="rowheader" scope="row">{label}</th>
                {sums.map((sum, index) => (
                  <td role="cell" key={contenders[index].id}>{!sum ? "–" : sum.error ? <span className="cmp-warn">Did not finish</span> : value(sum)}</td>
                ))}
              </tr>
            ))}
          </tbody>
        ) : null}
        <tbody role="rowgroup" className="cmp-answers">
          {rows.map((row) => {
            const open = row.cells.find((cell) => cell.key === openKey);
            return (
              <Fragment key={row.task.id}>
                <tr role="row">
                  <th role="rowheader" scope="row">
                    {row.task.label}
                    <p>{row.task.prompt}</p>
                    {row.judgeNote ? <p className="cmp-judge-note">The judge: {row.judgeNote}</p> : null}
                  </th>
                  {row.cells.map((cell) => (
                    <Cell
                      key={cell.key}
                      cell={cell}
                      onOpen={onOpen}
                      isOpen={openKey === cell.key}
                    />
                  ))}
                </tr>
                {/* The evidence opens under the question it belongs to. At the foot of
                    the page it was a scroll away from the cell that asked for it. */}
                {open ? (
                  <tr role="row" className="cmp-detail-row">
                    <td role="cell" colSpan={contenders.length + 1}>{renderDetail(open, row.task)}</td>
                  </tr>
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function CellDetail({ cell, task, config, onClose, judgeOn, deterministic }) {
  if (!cell || !task) return null;
  const { outcome } = cell;
  const generation = config?.generation || {};
  const note = evaluationNote(outcome, { deterministic, judgeOn });
  const facts = [
    ["First words", saidAsTime(outcome?.time_to_first_token_ms) || "not recorded"],
    ["Whole answer", saidAsTime(outcome?.duration_ms) || "–"],
    ["Length", outcome?.completion_tokens ? `${outcome.completion_tokens} tokens` : "–"],
    outcome?.thinking_tokens ? ["Of that, thinking", `about ${outcome.thinking_tokens} tokens`] : null,
    ["Model", `${cell.contender.model}${cell.contender.version ? ` (${cell.contender.version})` : ""}`],
    ["Thinking", generation.allow_thinking ? "On" : "Off"],
    ["Longest answer allowed", `${generation.max_output_tokens || task.max_tokens} tokens`],
    ["Temperature", generation.temperature ?? 0],
    config?.grader_version ? ["Checks", `version ${config.grader_version}`] : null,
  ].filter(Boolean);
  return (
    <section className="cmp-detail" aria-label={`${cell.contender.display_name}, ${task.label}`}>
      <header>
        <h3>{cell.contender.display_name}: {task.label}</h3>
        <button type="button" className="cmp-icon" aria-label="Close details" onClick={onClose}>
          <Icon name="close" />
        </button>
      </header>

      <pre>{outcome?.answer || "(nothing)"}</pre>
      {outcome?.message ? <p className="cmp-warn">{outcome.message}</p> : null}
      {outcome?.thinking ? (
        <details className="cmp-fold">
          <summary>What it thought first</summary>
          <pre>{outcome.thinking}</pre>
        </details>
      ) : null}
      <details className="cmp-fold">
        <summary>The question as it was sent</summary>
        <pre>{task.prompt}</pre>
      </details>

      <div className="cmp-detail-cols">
        <div>
          <h4>How it was judged</h4>
          {outcome?.checks?.length ? (
            <>
              <p>Checks passed: <strong>{saidAsScore(outcome.score)}</strong>{task.rubric ? `. ${task.rubric}` : ""}</p>
              <ul className="cmp-checks">
                {outcome.checks.map((check) => (
                  <li key={check.label} className={`cmp-check-${check.status}`}>
                    <span aria-hidden="true">{CHECK_MARK[check.status]}</span>
                    <span>
                      <span className="sr-only">{CHECK_WORD[check.status]}: </span>
                      {check.label}
                      {check.detail ? <small>{check.detail}</small> : null}
                    </span>
                  </li>
                ))}
              </ul>
            </>
          ) : null}
          {outcome?.judge_score !== null && outcome?.judge_score !== undefined ? (
            <p>
              Rating{config?.judge?.display_name ? ` from ${config.judge.display_name}` : ""}:{" "}
              <strong>{saidAsRating(outcome.judge_score)}</strong>{outcome.judge_note ? `. ${outcome.judge_note}` : ""}
            </p>
          ) : null}
          {note ? <p>{note}</p> : null}
        </div>
        <div>
          <h4>Time and settings</h4>
          <dl>
            {facts.map(([name, value]) => <div key={name}><dt>{name}</dt><dd>{value}</dd></div>)}
          </dl>
        </div>
      </div>
    </section>
  );
}

export default function CompareModels() {
  const [candidates, setCandidates] = useState([]);
  const [discoverable, setDiscoverable] = useState([]);
  const [adding, setAdding] = useState("");
  const [useCases, setUseCases] = useState([]);
  const [meta, setMeta] = useState({ min_models: 2, max_models: 4, max_custom_prompts: 10 });
  const [selected, setSelected] = useState([]);
  const [useCase, setUseCase] = useState("coding");
  const [prompts, setPrompts] = useState([""]);
  const [depth, setDepth] = useState(3);
  const [deterministic, setDeterministic] = useState(true);
  const [judgeId, setJudgeId] = useState("");
  const [rubric, setRubric] = useState("");
  const [temperature, setTemperature] = useState(0);
  const [maxTokens, setMaxTokens] = useState("");
  const [allowThinking, setAllowThinking] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const [phase, setPhase] = useState("setup");
  const [config, setConfig] = useState(null);
  const [outcomes, setOutcomes] = useState({});
  const [states, setStates] = useState({});
  const [comparison, setComparison] = useState(null);
  const [progress, setProgress] = useState({ completed: 0, total: 0 });
  const [notice, setNotice] = useState("");
  const [estimate, setEstimate] = useState(0);
  const [openKey, setOpenKey] = useState("");
  const [setupOpen, setSetupOpen] = useState(false);
  const runRef = useRef(null);

  const absorb = useCallback((payload) => {
    setCandidates(payload.candidates || []);
    setDiscoverable(payload.discoverable || []);
  }, []);

  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        const payload = await api.compareCandidates();
        if (cancelled) return;
        absorb(payload);
        setUseCases(payload.use_cases || []);
        setMeta({
          min_models: payload.min_models,
          max_models: payload.max_models,
          max_custom_prompts: payload.max_custom_prompts,
          max_depth: payload.max_depth,
          limits: payload.limits || {},
        });
        setRubric(payload.default_rubric || "");

        const saved = readRemembered();
        const available = new Set((payload.candidates || []).map((item) => item.id));
        // Only restore models that are still set up; a remembered choice that has since
        // been deleted would make the run fail for a reason the user cannot see.
        const restored = (saved?.selected || []).filter((id) => available.has(id));
        setSelected(
          restored.length >= 2
            ? restored
            : (payload.candidates || []).slice(0, 2).map((item) => item.id),
        );
        if (saved?.useCase) setUseCase(saved.useCase);
        if (saved?.depth) setDepth(saved.depth);
      } catch (caught) {
        if (!cancelled) setError(describeLoadFailure(caught.message));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  const useCaseRow = useCases.find((item) => item.id === useCase);
  const isCustom = useCase === "custom";
  // How far the control turns, and how many *different* questions exist behind it.
  // They are not the same number, and the difference is what the note below explains.
  const maxDepth = meta.max_depth || 100;
  const packSize = useCaseRow?.task_count || 0;
  const effectiveDepth = isCustom ? prompts.filter((p) => p.trim()).length : Math.min(depth, maxDepth || 1);
  const judgeOn = Boolean(judgeId);
  const deterministicAvailable = useCaseRow ? useCaseRow.deterministic_available : true;

  useEffect(() => {
    remember({ selected, useCase, depth });
  }, [selected, useCase, depth]);

  const missing = whatIsMissing({
    selected,
    useCase,
    prompts,
    deterministic: deterministic && deterministicAvailable,
    judgeOn,
    limits: meta,
  });

  const tasks = config?.tasks || [];
  const contenders = config?.contenders || [];
  const rows = useMemo(
    () => buildGrid({ tasks, contenders, outcomes, states }),
    [tasks, contenders, outcomes, states],
  );
  function pickModel(index, value) {
    if (value.startsWith(ADD_PREFIX)) {
      addModelInto(index, value.slice(ADD_PREFIX.length));
      return;
    }
    setSelected((current) => current.map((item, i) => (i === index ? value : item)));
  }

  function addSlot() {
    const spare = candidates.find((item) => !selected.includes(item.id));
    // A slot with nothing in it is a run that cannot start, so a new one arrives
    // already holding whichever model is not yet spoken for.
    setSelected((current) => [...current, spare ? spare.id : ""]);
  }

  function removeSlot(index) {
    setSelected((current) => current.filter((_, i) => i !== index));
  }

  async function addModelInto(index, model) {
    if (adding) return;
    const found = discoverable.find((item) => item.model === model);
    setAdding(model);
    setError("");
    try {
      const payload = await api.addComparisonModel(model, found?.base_url || "");
      absorb(payload);
      // Straight into the slot it was chosen from: setting a model up here is only ever
      // a step towards comparing it, so making the user then go and find it is a wasted
      // one.
      const added = (payload.candidates || []).find((row) => row.model === model);
      if (added) {
        setSelected((current) => current.map((item, i) => (i === index ? added.id : item)));
      }
    } catch (caught) {
      setError(caught.message || `Could not set up ${model}.`);
    } finally {
      setAdding("");
    }
  }

  // Priced whenever the configuration changes, so the wait shown is this run's wait
  // rather than a generic figure that is wrong for most configurations.
  useEffect(() => {
    if (missing || phase === "running" || loading) return undefined;
    let cancelled = false;
    const timer = setTimeout(async () => {
      try {
        const payload = await api.comparePlan(requestBody());
        if (!cancelled) setEstimate(payload.estimate_seconds || 0);
      } catch {
        if (!cancelled) setEstimate(0);
      }
    }, 250);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    missing, phase, loading, selected, useCase, depth, prompts, judgeId, deterministic,
    temperature, maxTokens, allowThinking,
  ]);

  function requestBody() {
    return {
      model_ids: selected,
      use_case: useCase,
      depth: effectiveDepth,
      prompts: isCustom ? prompts.filter((item) => item.trim()) : [],
      judge_id: judgeId || null,
      judge_rubric: judgeOn ? rubric : "",
      deterministic: deterministic && deterministicAvailable,
      temperature: Number(temperature) || 0,
      max_output_tokens: maxTokens ? Number(maxTokens) : null,
      allow_thinking: allowThinking,
    };
  }

  const start = useCallback(async () => {
    if (missing) return;
    const runId = `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
    const controller = new AbortController();
    runRef.current = { runId, controller };

    setPhase("running");
    setSetupOpen(false);
    setError("");
    setNotice("");
    setComparison(null);
    setOutcomes({});
    setStates({});
    setConfig(null);
    setOpenKey("");
    setProgress({ completed: 0, total: 0 });
    const names = new Map();

    try {
      await api.runComparison(
        { ...requestBody(), run_id: runId },
        (event) => {
          if (event.type === "started") {
            setConfig(event.config);
            (event.config?.contenders || []).forEach((item) => names.set(item.id, item.display_name));
            setProgress({ completed: 0, total: event.total_cells || 0 });
            setEstimate(event.config?.estimate_seconds || 0);
          } else if (event.type === "cell_state") {
            setStates((current) => ({
              ...current,
              [`${event.contender_id}::${event.task_id}`]: event.state,
            }));
          } else if (event.type === "contender_failed") {
            // Every cell this model has not reached is settled now rather than left
            // spinning: the run continues without it, and a column of "Queued" that
            // never changes is the worst thing the grid could show.
            setStates((current) => {
              const next = { ...current };
              (event.tasks || []).forEach((taskId) => {
                next[`${event.contender_id}::${taskId}`] = "error";
              });
              return next;
            });
            setNotice(`${names.get(event.contender_id) || event.contender_id}: ${event.message}`);
          } else if (event.type === "result") {
            setOutcomes((current) => ({
              ...current,
              [`${event.contender_id}::${event.task_id}`]: event,
            }));
            setStates((current) => ({
              ...current,
              [`${event.contender_id}::${event.task_id}`]: event.state,
            }));
          } else if (event.type === "progress") {
            setProgress({ completed: event.completed, total: event.total });
          } else if (event.type === "judging") {
            setNotice(`${event.judge} is rating the answers.`);
          } else if (event.type === "judged") {
            setNotice("");
            setOutcomes((current) => {
              const key = `${event.contender_id}::${event.task_id}`;
              const found = current[key];
              return found
                ? {
                  ...current,
                  [key]: {
                    ...found,
                    judge_score: event.judge_score,
                    judge_note: event.judge_note,
                  },
                }
                : current;
            });
          } else if (event.type === "judge_failed") {
            setNotice(event.message || "");
          } else if (event.type === "done") {
            setComparison(event.comparison);
            setConfig(event.comparison.config);
            // Anything still unsettled ends here. Without this a cancelled run leaves
            // cells reading "Generating…" for ever.
            setStates((current) => {
              const next = { ...current };
              Object.keys(next).forEach((key) => {
                if (next[key] === "generating" || next[key] === "evaluating") {
                  next[key] = event.comparison.cancelled ? "cancelled" : "error";
                }
              });
              return next;
            });
          }
        },
        controller.signal,
      );
    } catch (caught) {
      setError(caught.message || "The comparison did not finish.");
    } finally {
      setPhase("done");
      runRef.current = null;
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [missing, selected, useCase, effectiveDepth, prompts, judgeId, rubric, deterministic,
    temperature, maxTokens, allowThinking, deterministicAvailable]);

  function stop() {
    const live = runRef.current;
    if (!live) return;
    // The server is told first: it holds the connections to the models, so this is what
    // actually stops them generating. Aborting the fetch only stops the browser waiting.
    api.cancelComparison(live.runId).catch(() => {});
    setNotice("Stopping.");
  }

  const running = phase === "running";
  const summaries = comparison?.summaries || [];
  // Before the first run the setup is the page. After it, the results are, so the setup
  // folds down to one line that says what was compared -- until someone asks to edit it.
  const setupExpanded = phase === "setup" || setupOpen;
  const chosenNames = selected
    .map((id) => candidates.find((item) => item.id === id)?.display_name)
    .filter(Boolean);
  const evaluationLabel = [
    deterministic && deterministicAvailable ? "checked" : "",
    judgeOn ? "rated by a model" : "",
  ].filter(Boolean).join(" and ") || "not judged";

  return (
    <div className="ws-panel cmp">
      <div className={`cmp-inner${phase === "setup" ? "" : " wide"}`}>
        <h1>Compare models</h1>
        <p className="cmp-lead">
          Ask several models the same tasks you actually care about, then read what came
          back, how it scored and how long it took. For models running on this computer,
          nothing you type leaves it.
        </p>

        {error ? <div className="neo-error" role="alert">{error}</div> : null}

        {loading ? (
          <p className="cmp-quiet" role="status">Looking at which models are set up</p>
        ) : (
          <>
            <section className={`cmp-setup${setupExpanded ? "" : " folded"}`} aria-label="What to compare">
              {setupExpanded ? (
                <>
                  <ModelSlots
                    candidates={candidates}
                    discoverable={discoverable}
                    selected={selected}
                    onPick={pickModel}
                    onAddSlot={addSlot}
                    onRemoveSlot={removeSlot}
                    adding={adding}
                    min={meta.min_models || 2}
                    max={meta.max_models || 4}
                  />

                  <div className="cmp-pair">
                    <div className="cmp-field">
                      <label htmlFor="cmp-usecase">What to ask them about</label>
                      <select
                        id="cmp-usecase"
                        value={useCase}
                        onChange={(event) => setUseCase(event.target.value)}
                      >
                        {useCases.map((item) => (
                          <option key={item.id} value={item.id}>
                            {item.label}
                          </option>
                        ))}
                      </select>
                      {useCaseRow?.detail ? <p className="cmp-hint">{useCaseRow.detail}</p> : null}
                    </div>

                    {isCustom ? null : (
                      <div className="cmp-field">
                        <label htmlFor="cmp-depth">How many questions</label>
                        <div className="cmp-stepper">
                          <button
                            type="button"
                            aria-label="Fewer questions"
                            disabled={effectiveDepth <= 1}
                            onClick={() => setDepth(Math.max(1, effectiveDepth - 1))}
                          >
                            −
                          </button>
                          <input
                            id="cmp-depth"
                            type="number"
                            min={1}
                            max={Math.max(1, maxDepth)}
                            value={effectiveDepth}
                            aria-describedby="cmp-depth-note"
                            onChange={(event) => setDepth(Number(event.target.value) || 1)}
                          />
                          <button
                            type="button"
                            aria-label="More questions"
                            disabled={effectiveDepth >= maxDepth}
                            onClick={() => setDepth(Math.min(maxDepth, effectiveDepth + 1))}
                          >
                            +
                          </button>
                        </div>
                        <p className="cmp-hint" id="cmp-depth-note" title={describeDepth(effectiveDepth, packSize)}>
                          {!packSize ? "More of them is steadier, and takes longer."
                            : effectiveDepth >= packSize ? `All ${packSize} in this set.`
                              : `Out of ${packSize}, picked at random for each run.`}
                        </p>
                      </div>
                    )}
                  </div>

                  {isCustom ? (
                    <QuestionList
                      prompts={prompts}
                      max={meta.max_custom_prompts || 10}
                      onChange={(index, value) =>
                        setPrompts((current) => current.map((item, i) => (i === index ? value : item)))
                      }
                      onAdd={() => setPrompts((current) => [...current, ""])}
                      onRemove={(index) =>
                        setPrompts((current) => current.filter((_, i) => i !== index))
                      }
                    />
                  ) : null}

                  <fieldset className="cmp-field">
                    <legend>How to judge the answers</legend>
                    <label className={`cmp-choice${deterministicAvailable ? "" : " disabled"}`}>
                      <input
                        type="checkbox"
                        checked={deterministic && deterministicAvailable}
                        disabled={!deterministicAvailable}
                        onChange={(event) => setDeterministic(event.target.checked)}
                      />
                      <span>
                        Check them against known right answers
                        <small>
                          {deterministicAvailable
                            ? "The same fixed checks for every model. You can read each one."
                            : "Your own questions have no right answer to check. Read the answers side by side, or let a model rate them."}
                        </small>
                      </span>
                    </label>
                    <label className="cmp-choice">
                      <input
                        type="checkbox"
                        checked={judgeOn}
                        onChange={(event) =>
                          setJudgeId(event.target.checked ? candidates[0]?.id || "" : "")
                        }
                      />
                      <span>
                        Let a model rate them
                        <small>It gives each answer a mark out of ten, shown apart from the checks.</small>
                      </span>
                    </label>
                    {judgeOn ? (
                      <div className="cmp-judge">
                        <label htmlFor="cmp-judge">Which model rates them</label>
                        <select
                          id="cmp-judge"
                          value={judgeId}
                          onChange={(event) => setJudgeId(event.target.value)}
                        >
                          {candidates.map((item) => (
                            <option key={item.id} value={item.id}>
                              {item.display_name}
                              {selected.includes(item.id) ? " (also being compared)" : ""}
                            </option>
                          ))}
                        </select>
                        {selected.includes(judgeId) ? (
                          <p className="cmp-warn">
                            This model is in the comparison. Models tend to prefer their own
                            answers, so read its ratings with that in mind.
                          </p>
                        ) : null}
                        <details className="cmp-fold">
                          <summary>What it is told to look for</summary>
                          <textarea
                            id="cmp-rubric"
                            aria-label="What the judge is told to look for"
                            rows={5}
                            value={rubric}
                            onChange={(event) => setRubric(event.target.value)}
                          />
                        </details>
                      </div>
                    ) : null}
                  </fieldset>

                  <details className="cmp-fold cmp-advanced">
                    <summary>
                      Advanced
                      <span>
                        {[
                          `Thinking ${allowThinking ? "on" : "off"}`,
                          `temperature ${Number(temperature) || 0}`,
                          maxTokens ? `at most ${maxTokens} tokens` : "length set by each question",
                        ].join(", ")}
                      </span>
                    </summary>
                    <label className="cmp-choice">
                      <input
                        type="checkbox"
                        checked={allowThinking}
                        onChange={(event) => setAllowThinking(event.target.checked)}
                      />
                      <span>
                        Let them think first
                        <small>
                          Slower and often better, but with a short limit a model can spend all
                          of it on thinking.
                        </small>
                      </span>
                    </label>
                    <div className="cmp-pair">
                      <div className="cmp-field">
                        <label htmlFor="cmp-max-tokens">Longest answer allowed, in tokens</label>
                        <input
                          id="cmp-max-tokens"
                          type="number"
                          min={meta.limits?.min_output_tokens || 32}
                          max={meta.limits?.max_output_tokens || 4096}
                          placeholder="Set by each question"
                          value={maxTokens}
                          onChange={(event) => setMaxTokens(event.target.value)}
                        />
                        <p className="cmp-hint">A token is a short piece of a word.</p>
                      </div>
                      <div className="cmp-field">
                        <label htmlFor="cmp-temperature">Temperature</label>
                        <input
                          id="cmp-temperature"
                          type="number"
                          min={0}
                          max={meta.limits?.max_temperature || 2}
                          step={0.1}
                          value={temperature}
                          onChange={(event) => setTemperature(event.target.value)}
                        />
                        <p className="cmp-hint">Zero keeps the answers steady between runs.</p>
                      </div>
                    </div>
                  </details>
                </>
              ) : (
                <div className="cmp-summary">
                  <strong>{chosenNames.join(" and ")}</strong>
                  <span className="cmp-facts">
                    <span>{useCaseRow?.label || "Your questions"}</span>
                    <span>{effectiveDepth} {effectiveDepth === 1 ? "question" : "questions"}</span>
                    <span>{evaluationLabel}</span>
                  </span>
                </div>
              )}

              <footer>
                {running ? (
                  <button type="button" className="neo-button cmp-run" onClick={stop}>Stop</button>
                ) : (
                  <button
                    type="button"
                    className={`neo-button cmp-run${setupExpanded ? " primary" : ""}`}
                    onClick={start}
                    disabled={Boolean(missing)}
                  >
                    {phase === "done" ? "Run it again" : "Compare them"}
                  </button>
                )}
                {!running && phase !== "setup" ? (
                  <button type="button" className="neo-button" onClick={() => setSetupOpen(!setupOpen)}>
                    {setupOpen ? "Close" : "Change"}
                  </button>
                ) : null}
                {/* The bar is the honest shape of a wait that can be a hundred answers
                    long: a count alone leaves you doing the arithmetic. */}
                {running && progress.total ? (
                  <div
                    className="cmp-bar"
                    role="progressbar"
                    aria-valuenow={progress.completed}
                    aria-valuemin={0}
                    aria-valuemax={progress.total}
                    aria-label="Responses complete"
                  >
                    <div style={{ width: `${(progress.completed / progress.total) * 100}%` }} />
                  </div>
                ) : null}
                <span className="cmp-progress">
                  {running
                    ? (progress.total
                      ? progressLabel(progress.completed, progress.total)
                      : "Starting the models")
                    : missing || (setupExpanded ? saidAsWait(estimate) : "")}
                </span>
              </footer>
            </section>

            {notice ? <p className="cmp-quiet" role="status">{notice}</p> : null}

            {summaries.length ? (
              <section className="cmp-results">
                <p className="cmp-tradeoff">{describeTradeoff(summaries)}</p>
                {comparison?.judged_by ? (
                  <p className="cmp-hint">
                    Ratings out of ten are the opinion of {comparison.judged_by}, kept separate from the checks.
                  </p>
                ) : null}
                {comparison?.cancelled ? (
                  <p className="cmp-hint">You stopped this one early.</p>
                ) : null}
                {[...new Set([
                  ...summaries.filter((item) => item.error).map((item) => `${item.contender.display_name}: ${item.error}`),
                  ...(comparison?.errors || []),
                ])].map((item) => (
                  <p key={item} className="cmp-warn">{item}</p>
                ))}
              </section>
            ) : null}

            <Results
              rows={rows}
              contenders={contenders}
              summaries={summaries}
              judgedBy={comparison?.judged_by}
              openKey={openKey}
              onOpen={(cell) => setOpenKey(openKey === cell.key ? "" : cell.key)}
              renderDetail={(cell, task) => (
                <CellDetail
                  cell={cell}
                  task={task}
                  config={config}
                  judgeOn={judgeOn}
                  deterministic={deterministic && deterministicAvailable}
                  onClose={() => setOpenKey("")}
                />
              )}
            />
          </>
        )}
      </div>
    </div>
  );
}
