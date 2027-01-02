import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api.js";
import { modelInstall, useModelInstall } from "./modelInstall.js";
import Icon from "./WorkspaceIcon.jsx";
import "./localAi.css";

// How each verdict is worded on screen. The backend decides which tier a model is in;
// this only names it. Never a number, and never a unit.
export const TIER_LABEL = {
  comfortable: "Runs comfortably",
  good: "Runs well",
  tight: "Runs, but only just",
  too_big: "Too big for this computer",
};

// The order the groups appear in, best first.
const TIER_ORDER = ["comfortable", "good", "tight"];

// How many models the list shows before "Show all". The catalog runs to thirty-odd and
// nearly all of them fit a modern machine, so the full list on arrival was a wall of
// near-identical rows that buried the few worth reading.
export const PREVIEW_COUNT = 6;

const REMEMBERED_GOAL = "neo.localModels.goal";

/**
 * Split recommendations into the groups the screen shows.
 *
 * Exported as a plain function because the grouping *is* the feature -- "which of
 * these can I actually run" is the whole question -- and the frontend suite renders to
 * static markup with no way to click anything. Same reason engineOptions and
 * engineState are shaped this way.
 */
export function groupByHowTheyRun(items = []) {
  const fits = items.filter((item) => item.fit.tier !== "too_big");
  const groups = TIER_ORDER.map((tier) => ({
    tier,
    label: TIER_LABEL[tier],
    items: fits.filter((item) => item.fit.tier === tier),
  })).filter((group) => group.items.length > 0);

  return {
    top: fits[0] || null,
    // The top pick is shown on its own card above, so it is not repeated in its group.
    groups: groups.map((group) => ({
      ...group,
      items: group.items.filter((item) => item !== fits[0]),
    })).filter((group) => group.items.length > 0),
    tooBig: items.filter((item) => item.fit.tier === "too_big"),
  };
}

/**
 * The groups cut down to the first ``count`` models, best first, unless everything was
 * asked for. Groups keep their order and labels; one emptied by the cut is dropped.
 */
export function previewGroups(groups = [], { showAll = false, count = PREVIEW_COUNT } = {}) {
  if (showAll) return groups;
  let left = count;
  return groups
    .map((group) => {
      const items = group.items.slice(0, Math.max(0, left));
      left -= items.length;
      return { ...group, items };
    })
    .filter((group) => group.items.length > 0);
}

/** Whether the wizard should run, i.e. whether any goal has been chosen before. */
export function shouldAskFirst(rememberedGoals) {
  return !rememberedGoals || rememberedGoals.length === 0;
}

/**
 * The goals stored for next time. Written comma-separated, so a value saved when only
 * one goal could be chosen ("coding") still reads back as that one goal.
 */
export function parseRememberedGoals(value) {
  return [...new Set(String(value || "").split(",").map((goal) => goal.trim()).filter(Boolean))];
}

/**
 * Add or remove one goal. The last one cannot be removed: with nothing chosen there is
 * nothing to rank models for, and an empty list would read as a broken screen.
 */
export function toggleGoal(selected, goal) {
  if (selected.includes(goal)) {
    return selected.length > 1 ? selected.filter((each) => each !== goal) : selected;
  }
  return [...selected, goal];
}

export function readRememberedGoals() {
  try {
    return parseRememberedGoals(window.localStorage.getItem(REMEMBERED_GOAL));
  } catch {
    // A private window, or storage turned off. Asking again is a fine fallback.
    return [];
  }
}

export function rememberGoals(goals) {
  try {
    window.localStorage.setItem(REMEMBERED_GOAL, goals.join(","));
  } catch {
    // Not worth surfacing: the screen still works, it just asks again next time.
  }
}

function GoalPicker({ goals, selected, onToggle, heading, children }) {
  return (
    <section className="la-ask">
      <h2>{heading}</h2>
      <p className="la-small">Choose as many as you like.</p>
      <div className="la-goals" role="group" aria-label={heading}>
        {goals.map((goal) => {
          const on = selected.includes(goal.id);
          return (
            <button
              key={goal.id}
              type="button"
              className={`la-goal${on ? " on" : ""}`}
              aria-pressed={on}
              onClick={() => onToggle(goal.id)}
            >
              <i aria-hidden="true">{on ? <Icon name="check" /> : null}</i>
              <span>{goal.label}<small>{goal.detail}</small></span>
            </button>
          );
        })}
      </div>
      {children}
    </section>
  );
}

// Once there are results the question is a filter, so it shrinks to one row of switches.
// The description each one carried is still there, on hover.
export function GoalChips({ goals, selected, onToggle }) {
  return (
    <div className="la-chips" role="group" aria-label="What do you want it for?">
      <span>Use it for</span>
      {goals.map((goal) => {
        const on = selected.includes(goal.id);
        return (
          <button
            key={goal.id}
            type="button"
            className={`la-chip${on ? " on" : ""}`}
            aria-pressed={on}
            title={goal.detail}
            onClick={() => onToggle(goal.id)}
          >
            {goal.label}
          </button>
        );
      })}
    </div>
  );
}

/** The specifications side by side, set apart by space. */
export function Specs({ parts }) {
  return <p className="la-figures">{parts.filter(Boolean).map((part) => <span key={part}>{part}</span>)}</p>;
}

// The three things anyone deciding wants to know, as labelled sentences rather than a
// bulleted list -- the label is what makes each one findable at a glance.
function PlainFacts({ plain }) {
  return (
    <dl className="la-facts">
      <div>
        <dt>Speed</dt>
        <dd>{plain.speed}</dd>
      </div>
      <div>
        <dt>Download</dt>
        <dd>{plain.download}</dd>
      </div>
      <div>
        <dt>Quality</dt>
        <dd>{plain.compression}</dd>
      </div>
    </dl>
  );
}

/** How it goes with a model whose own row is not in sight. */
export function InstallProgress({ state, onCancel, onChat }) {
  return (
    <div className="la-install">
      <p className={state.status === "failed" ? "la-problem" : "la-small"} role="status">{state.message}</p>
      {state.status === "working" && typeof state.percent === "number" ? <Progress percent={state.percent} label="Downloading the model" /> : null}
      {state.problem ? <p className="la-problem" role="alert">{state.problem}</p> : null}
      {state.status === "working" ? <div className="la-buttons"><button type="button" className="neo-button" onClick={onCancel} disabled={state.cancelling}>{state.cancelling ? "Cancelling" : "Cancel"}</button></div> : null}
      {state.status === "done" && onChat ? <div className="la-buttons"><button type="button" className="neo-button primary" onClick={onChat}>Start a chat</button></div> : null}
    </div>
  );
}

export function InstallButton({ item, state, onInstall, onCancel, onChat, primary = false }) {
  const oneClick = item.install_options?.[0]?.kind === "one_click";
  if (item.installed) {
    const fresh = state?.status === "done";
    return (
      <div className="la-install">
        <p className="la-small" role="status">{fresh ? state.message : "Already on this computer."}</p>
        {fresh && onChat ? <div className="la-buttons"><button type="button" className="neo-button primary" onClick={onChat}>Start a chat</button></div> : null}
      </div>
    );
  }
  if (!oneClick) {
    return <p className="la-small">This one has to be set up by hand.</p>;
  }

  const busy = state?.status === "working";
  return (
    <div className="la-install">
      <div className="la-buttons">
        <button
          type="button"
          className={`neo-button${primary ? " primary" : ""}`}
          onClick={() => onInstall(item)}
          disabled={busy}
        >
          {busy ? "Setting up" : "Set this up for me"}
        </button>
        {busy ? <button type="button" className="neo-button" onClick={() => onCancel(item)} disabled={state.cancelling}>{state.cancelling ? "Cancelling" : "Cancel"}</button> : null}
        {state?.downloadUrl ? (
          <a className="la-link" href={state.downloadUrl} target="_blank" rel="noreferrer">Get Ollama</a>
        ) : null}
      </div>
      {state?.message ? (
        <p className={state.status === "failed" ? "la-problem" : "la-small"} role="status">{state.message}</p>
      ) : null}
      {busy && state.problem ? <p className="la-problem" role="alert">{state.problem}</p> : null}
      {busy && typeof state.percent === "number" ? <Progress percent={state.percent} label={`Downloading ${item.model.display_name}`} /> : null}
    </div>
  );
}

/** For somebody with no model yet: one that is here much sooner than the best one. */
export function SoonerModel({ item, wait, later, onStart }) {
  return (
    <div className="la-sooner">
      <p><strong>Want to start sooner?</strong> {item.model.display_name} is smaller and here in {wait}. You can add {later} later.</p>
      <button type="button" className="neo-button" onClick={() => onStart(item)}>Start with {item.model.display_name}</button>
    </div>
  );
}

/** How far a download is. */
export function Progress({ percent, label }) {
  return (
    <div className="la-bar" role="progressbar" aria-label={label} aria-valuenow={percent} aria-valuemin={0} aria-valuemax={100}>
      <span style={{ width: `${percent}%` }} />
    </div>
  );
}

function ModelRow({ item, expanded, onToggle, installState, onInstall, onCancelInstall, onChat }) {
  const { model, fit, plain } = item;
  return (
    <li className="la-item">
      <div className="la-item-main">
        <button type="button" className="la-more" aria-expanded={expanded} onClick={() => onToggle(model.id)}>
          <Icon name="next" />{model.display_name}
        </button>
        {item.installed ? <em>On this computer</em> : null}
        <span>{plain.short.split(" · ").join(", ")}</span>
      </div>
      {expanded ? (
        <div className="la-details">
          <p>{plain.fit}</p>
          <PlainFacts plain={plain} />
          {fit.data_caveat ? <p className="la-caveat">{fit.data_caveat}</p> : null}
          <InstallButton
            item={item}
            state={installState}
            onInstall={onInstall}
            onCancel={onCancelInstall}
            onChat={onChat}
          />
          <p className="la-small">Made by {String(model.id).split("/")[0]}. {model.license ? `Licence: ${model.license}` : "Licence not stated"}.</p>
        </div>
      ) : null}
    </li>
  );
}

// The specifications worth showing, and only the ones that were actually established.
// A scan that could not see the machine -- Neo in a container with the engine on the
// host it cannot reach -- has no processor name and no memory figure, and printing
// "0 GB" beside an empty label reads as a broken screen rather than as an unanswered
// question. The note underneath is what explains it.
export function specsOf(machine) {
  const specs = [];
  if (machine.cpu_name) specs.push({ label: "Processor", value: machine.cpu_name });
  // Named here because the summary above only mentions it on a shared-memory machine,
  // and someone with a discrete card wants to see which one Neo found.
  if (machine.gpu_name && !machine.unified_memory) {
    specs.push({ label: "Graphics", value: machine.gpu_name });
  }
  if (machine.total_memory_gb > 0) {
    specs.push({ label: "Memory", value: `${machine.total_memory_gb} GB` });
  }
  if (machine.usable_memory_gb > 0) {
    specs.push({ label: "Available for AI", value: `${machine.usable_memory_gb} GB` });
  }
  return specs;
}

// The same specifications as one line under the title, each worded to stand alone.
const SPEC_PHRASE = {
  Memory: (value) => `${value} memory`,
  "Available for AI": (value) => `${value} usable for AI`,
};

export function specLine(machine) {
  return specsOf(machine)
    .map((spec) => (SPEC_PHRASE[spec.label] ? SPEC_PHRASE[spec.label](spec.value) : spec.value))
    .join(" · ");
}

export default function LocalModels({ onChat }) {
  const [goals, setGoals] = useState([]);
  const [chosen, setChosen] = useState(() => readRememberedGoals());
  const [asking, setAsking] = useState(() => shouldAskFirst(readRememberedGoals()));
  const [machine, setMachine] = useState(null);
  const [items, setItems] = useState([]);
  const [sooner, setSooner] = useState(null);
  const [loading, setLoading] = useState(false);
  const [rescanning, setRescanning] = useState(false);
  const [error, setError] = useState("");
  const [expandedId, setExpandedId] = useState(null);
  const [showTooBig, setShowTooBig] = useState(false);
  const [showAll, setShowAll] = useState(false);
  const installing = useModelInstall();
  // Goals can now be toggled in quick succession, and each toggle asks again. Only
  // the newest answer may land, or a slow earlier one would overwrite it.
  const latestLoad = useRef(0);

  // The question and the scan start together. The scan is the slow half, so putting it
  // behind the question would leave someone watching a spinner before they had been
  // asked anything -- which is the one thing this screen is meant not to do.
  useEffect(() => {
    let alive = true;
    api
      .localModelGoals()
      .then((body) => alive && setGoals(body.goals || []))
      .catch(() => {});
    api
      .localModelScan()
      .then((body) => alive && setMachine(body))
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  const load = useCallback(
    async (picked, { fresh = false } = {}) => {
      if (!picked?.length) return;
      const ticket = ++latestLoad.current;
      setLoading(true);
      setError("");
      try {
        const body = await api.localModelRecommendations({ goals: picked, fresh });
        if (ticket !== latestLoad.current) return;
        setMachine(body.machine);
        setItems(body.recommendations || []);
        setSooner(body.sooner || null);
      } catch (caught) {
        if (ticket !== latestLoad.current) return;
        setError(caught.message || "Neo could not work out what this computer can run.");
      } finally {
        if (ticket === latestLoad.current) setLoading(false);
      }
    },
    [],
  );

  // A goal remembered from an older version of the list is dropped rather than sent,
  // since the server rejects goals it does not know. If nothing is left, ask again.
  useEffect(() => {
    if (!goals.length) return;
    setChosen((current) => {
      const known = current.filter((id) => goals.some((goal) => goal.id === id));
      if (known.length === current.length) return current;
      if (!known.length) setAsking(true);
      return known;
    });
  }, [goals]);

  const chosenKey = chosen.join(",");
  useEffect(() => {
    if (!chosen.length || asking) return;
    load(chosen);
    // chosenKey stands in for chosen: the same goals in a new array are not a change.
  }, [chosenKey, asking, load]);

  // A model that has just arrived belongs to those that are here.
  const arrived = installing?.status === "done" ? installing.id : null;
  const known = useRef(arrived);
  useEffect(() => {
    if (arrived && known.current !== arrived && chosen.length) load(chosen);
    known.current = arrived;
  }, [arrived, chosenKey, load]);

  // In the first-visit question, choosing only marks a goal; "Show me models" moves
  // on. Afterwards each change applies straight away, like the filter it now is.
  function toggleInQuestion(id) {
    setChosen((current) => (current.includes(id) ? current.filter((each) => each !== id) : [...current, id]));
  }

  function finishQuestion() {
    if (!chosen.length) return;
    rememberGoals(chosen);
    setAsking(false);
  }

  function toggleOnResults(id) {
    setChosen((current) => {
      const next = toggleGoal(current, id);
      if (next !== current) rememberGoals(next);
      return next;
    });
  }

  async function rescan() {
    setRescanning(true);
    try {
      await load(chosen, { fresh: true });
    } finally {
      setRescanning(false);
    }
  }

  const install = (item) => modelInstall.start(item.model.id);

  // Its own row, open, shows how it goes.
  function startSooner(item) {
    setExpandedId(item.model.id);
    install(item);
    requestAnimationFrame(() => document.querySelector('.la-more[aria-expanded="true"]')?.scrollIntoView({ block: "nearest" }));
  }

  const grouped = useMemo(() => groupByHowTheyRun(items), [items]);
  const fitCount = grouped.groups.reduce((total, group) => total + group.items.length, 0);
  const shownGroups = previewGroups(grouped.groups, { showAll });
  // What is on its way stays in sight, whatever is chosen or folded up below.
  const inSight = [grouped.top, ...shownGroups.flatMap((group) => group.items)].some((item) => item?.model.id === installing?.id);
  const apart = installing && !inSight && installing.status !== "cancelled" ? installing : null;

  const small = installing?.status === "working" ? null : items.find((item) => item.model.id === sooner?.id);

  if (asking) {
    return (
      <div className="ws-panel la">
        <div className="la-inner">
          <h1>Run AI on this computer</h1>
          <p className="la-lead">
            A model is the AI that writes the answers. Neo can run one here, so what you ask it stays on
            this computer. Web searches still send your search words out.
          </p>
          <GoalPicker
            goals={goals}
            selected={chosen}
            onToggle={toggleInQuestion}
            heading="What do you want to use it for?"
          >
            {goals.length ? (
              <button type="button" className="neo-button primary" onClick={finishQuestion} disabled={!chosen.length}>
                {chosen.length > 1 ? `Show models for these ${chosen.length}` : "Show me models"}
              </button>
            ) : null}
          </GoalPicker>
          <p className="la-small">
            {machine
              ? "Neo has finished looking at your computer."
              : "Neo is looking at your computer while you decide."}
          </p>
        </div>
      </div>
    );
  }

  return (
    <div className="ws-panel la">
      <div className="la-inner">
        <header className="la-head">
          <h1>Models on this computer</h1>
          <div className="la-head-actions">
            <button type="button" className="neo-button" onClick={rescan} disabled={rescanning}>
              {rescanning ? "Checking" : "Check again"}
            </button>
          </div>
          <p className="la-lead">{machine ? machine.summary : "Looking at what this computer can do."}</p>
          {machine ? <Specs parts={specLine(machine).split(" · ")} /> : null}
        </header>

        {(machine?.probe_notes || []).map((note) => (
          <p key={note.code} className={`la-note${note.severity === "warning" ? " warn" : ""}`}>
            {note.message}
          </p>
        ))}

        {error ? <div className="neo-error" role="alert">{error}</div> : null}

        {apart && !loading ? (
          <section className="la-pick">
            <h2>{items.find((item) => item.model.id === apart.id)?.model.display_name ?? apart.id}</h2>
            <InstallProgress state={apart} onCancel={modelInstall.cancel} onChat={onChat} />
          </section>
        ) : null}

        <GoalChips goals={goals} selected={chosen} onToggle={toggleOnResults} />

        {loading ? (
          <p className="la-checking" role="status">Working out what runs best here</p>
        ) : (
          <>
            {grouped.top ? (
              <section className="la-pick">
                <p className="la-small">Best for this</p>
                <h2>{grouped.top.model.display_name}</h2>
                <p>{grouped.top.plain.fit}</p>
                <PlainFacts plain={grouped.top.plain} />
                <InstallButton
                  item={grouped.top}
                  state={installing?.id === grouped.top.model.id ? installing : null}
                  onInstall={install}
                  onCancel={modelInstall.cancel}
                  onChat={onChat}
                  primary
                />
                {small ? <SoonerModel item={small} wait={sooner.wait} later={grouped.top.model.display_name} onStart={startSooner} /> : null}
              </section>
            ) : null}

            {shownGroups.map((group) => (
              <section key={group.tier} className="la-section">
                <h2>{group.label}</h2>
                <ul className="la-items">
                  {group.items.map((item) => (
                    <ModelRow
                      key={item.model.id}
                      item={item}
                      expanded={expandedId === item.model.id || (installing?.id === item.model.id && installing.status === "working")}
                      onToggle={(id) => setExpandedId(expandedId === id ? null : id)}
                      installState={installing?.id === item.model.id ? installing : null}
                      onInstall={install}
                      onCancelInstall={modelInstall.cancel}
                      onChat={onChat}
                    />
                  ))}
                </ul>
              </section>
            ))}
            {fitCount > PREVIEW_COUNT ? (
              <button type="button" className="la-link" aria-expanded={showAll} onClick={() => setShowAll(!showAll)}>
                {showAll ? "Show fewer" : `Show all ${fitCount} that run here`}
              </button>
            ) : null}

            {grouped.tooBig.length ? (
              <section className="la-section">
                <button type="button" className="la-link" aria-expanded={showTooBig} onClick={() => setShowTooBig(!showTooBig)}>
                  {showTooBig ? "Hide" : "Show"} {grouped.tooBig.length}{" "}
                  {grouped.tooBig.length === 1 ? "model" : "models"} this computer cannot run
                </button>
                {showTooBig ? (
                  <ul className="la-items">
                    {grouped.tooBig.map((item) => (
                      <li key={item.model.id} className="la-item">
                        <div className="la-item-main">
                          <strong>{item.model.display_name}</strong>
                          <span>{item.fit.reason}</span>
                        </div>
                      </li>
                    ))}
                  </ul>
                ) : null}
              </section>
            ) : null}
          </>
        )}
      </div>
    </div>
  );
}
