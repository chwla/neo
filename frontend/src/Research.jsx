import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "./api.js";
import { modelTitle } from "./chatPresentation.js";
import FeatureNotice from "./FeatureNotice.jsx";
import ResearchReport, { parseReport, revealAbout, tidyTitle } from "./ResearchReport.jsx";
import Icon from "./WorkspaceIcon.jsx";
import "./research.css";

/* Depth changes how thoroughly Neo investigates, not how long the report is. */
const DEPTHS = [
  ["quick", "Quick", "The main answer from the strongest sources. Stops as soon as it is settled."],
  ["standard", "Standard", "Every main part of the question, with sources checked against each other."],
  ["deep", "Deep", "More background, disagreements looked into, and the strictest checks."],
];

/* Questions to begin with, while there are no reports yet. One fills the box and starts nothing. */
const EXAMPLES = [
  "Is a heat pump worth it in an old house?",
  "Which e-reader is easiest to read in the sun?",
  "How do airlines decide the price of a seat?",
];

/* Where the person is by their clock, for a question whose answer depends on the country. */
const HERE = Intl.DateTimeFormat().resolvedOptions().timeZone;

const TERMINAL = new Set(["completed", "failed", "cancelled"]);

/* How a run ended, in the reader's terms. One chip, read from the run's completion status. */
const COMPLETION = {
  completed: ["Complete", ""],
  completed_with_gaps: ["Complete, with open questions", "warn"],
  ceiling_reached: ["Stopped at this depth's limit", "warn"],
  blocked: ["Search unavailable", "warn"],
  cancelled: ["Cancelled", ""],
  failed: ["Failed", "bad"],
};
/* Older runs stored only why the loop stopped; they are shown the same way. */
const LEGACY_COMPLETION = {
  coverage_sufficient: "completed",
  insufficient_evidence: "completed_with_gaps",
  budget_exhausted: "ceiling_reached",
  search_unavailable: "blocked",
  user_cancelled: "cancelled",
  failed: "failed",
};

/* What the run is doing now. The engine names the phase; this is how it reads. */
const PHASES = {
  planning: "Working out what to establish",
  finding_primary_evidence: "Looking for original sources",
  investigating: "Investigating",
  checking_conflicts: "Checking where sources disagree",
  expanding: "Following up what the evidence raised",
  verifying: "Checking every claim against its evidence",
  writing: "Writing the report",
};

/* The steps the engine names itself, before and after the phases above. */
const STEPS = {
  Queued: "Waiting for its turn",
  Starting: "Getting ready",
  "Loading model": "Getting ready",
  Planning: PHASES.planning,
  "Plan ready": PHASES.planning,
  "Building claims": PHASES.verifying,
  "Checking citations": PHASES.verifying,
  "Writing report": PHASES.writing,
};

/** What a run has been through so far, each stage once, the one it is in last. */
export function stagesOf(run) {
  const seen = new Set();
  for (const entry of run?.progress_log || []) {
    const label = PHASES[entry.phase] || STEPS[entry.current_step];
    if (!label) continue;
    seen.delete(label);
    seen.add(label);
  }
  return [...seen];
}

const SUFFICIENCY = {
  established: ["Confirmed", ""],
  hedged: ["Reported, not confirmed", "warn"],
  insufficient: ["Not confirmed", "warn"],
};
const BASIS = {
  decisive: "by the original record",
  convergent: "by independent sources that agree",
  reports: "by individual reports",
};
/* What became of the search for an original record, when it is worth saying. */
const ORIGIN = {
  sought_not_found: "no original record was found",
  located_unreadable: "the original record was found but could not be read",
};
const PROVENANCE = {
  A: ["verified publisher", ""],
  B: ["self-identified", ""],
  C: ["unverified", ""],
  D: ["weak", "warn"],
};
/* Why a page was set aside, and what kind of publisher it is, in plain words. */
const REJECTED = {
  irrelevant: "about something else",
  duplicate: "copy of another source",
  near_duplicate: "nearly the same as another source",
  poor_extraction: "could not be read properly",
  low_authority: "not reliable enough",
  insufficient_content: "too little on the page",
  wrong_entity: "about something else",
  stale: "out of date",
  fetch_failure: "could not be opened",
  unsupported_format: "in a form Neo cannot read",
  planted_instruction: "tried to give the AI orders",
};
const ROLE = {
  issuer_record: "first-hand source",
  institutional: "institution",
  independent_expert: "independent expert",
  reporting: "news report",
  reference: "reference work",
  community: "forum",
  aggregator: "collects other pages",
  promotional: "advertising",
};
/* What would settle a question of the plan. */
const SETTLED_BY = {
  issuer: "needs a first-hand source",
  measurement: "needs figures",
  consensus: "needs what experts agree on",
  evaluative: "needs independent reviews",
};
const CLAIM_FIT = {
  establishes: "settles it",
  supports: "supports it",
  context: "background only",
  insufficient: "cannot support a finding",
};

function capital(text) {
  return text ? text[0].toUpperCase() + text.slice(1) : "";
}

function words(value) {
  return String(value || "").replaceAll("_", " ");
}

/** What the list says about an earlier run beside its date; nothing when it simply ended well. */
function endingOf(item) {
  if (!TERMINAL.has(item.status)) return `Working on it, ${item.progress_percent || 0}%`;
  if (item.status === "failed") return "Did not finish";
  if (item.status === "cancelled") return "Stopped";
  return item.has_report ? "" : "No report";
}

function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "";
  }
}

function shortDate(iso) {
  if (!iso) return "";
  const value = new Date(iso);
  if (Number.isNaN(value.getTime())) return "";
  return value.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function relativeTime(iso) {
  const time = Date.parse(iso || "");
  if (Number.isNaN(time)) return "";
  const diff = Date.now() - time;
  if (diff < 60000) return "just now";
  if (diff < 3600000) return `${plural(Math.floor(diff / 60000), "minute")} ago`;
  if (diff < 86400000) return `${plural(Math.floor(diff / 3600000), "hour")} ago`;
  if (diff < 7 * 86400000) return `${plural(Math.floor(diff / 86400000), "day")} ago`;
  return shortDate(iso);
}

function isReviewed(source) {
  return source.fetch_outcome === "fetched" || source.fetch_outcome === "cached";
}

/** How a run ended, as one chip: its completion status, or what an older run recorded. */
export function completionOf(run) {
  const status = run?.metadata?.completion_status
    || LEGACY_COMPLETION[run?.metadata?.stop_reason]
    || (run?.status === "cancelled" ? "cancelled" : null);
  return status ? COMPLETION[status] : null;
}

/** What the run is doing now, in the reader's terms. */
export function phaseOf(run) {
  const log = run?.progress_log || [];
  const latest = log.length ? log[log.length - 1] : null;
  return [PHASES[latest?.phase] || run?.current_step || "Queued", latest];
}

function plural(count, noun) {
  return `${count} ${noun}${count === 1 ? "" : "s"}`;
}

/**
 * Where the answer stands, in a few plain facts for the run's header, from the same target
 * states the report is written from.
 *
 * Counted over the questions the plan asked, not the per-subject parts they were researched
 * through, so "3 of 4" means what a reader would count. Why, and how the run went, are in the
 * report's "About this research".
 */
export function heroFacts(run, metrics, states) {
  const top = (states || []).filter((state) => !plannedChild(run?.plan, state.target_id));
  const core = top.filter((state) => state.tier === "core");
  const contested = (targetId) => (states || []).some((state) => {
    const target = (run?.plan?.targets || []).find((item) => item.id === state.target_id);
    return (state.target_id === targetId || target?.parent_id === targetId)
      && (state.needs || []).some((need) => need.material && need.kind === "conflict_material");
  });
  const established = core.filter((state) => state.sufficiency === "established" && !contested(state.target_id));
  const facts = [];
  if (metrics?.sources_used) {
    facts.push(`${plural(metrics.sources_used, "source")} cited`);
    if (metrics.independent_domains) facts.push(`${metrics.independent_domains} independent`);
  }
  if (metrics?.sources_quoted) facts.push(`${metrics.sources_quoted} quoted unverified`);
  if (core.length) facts.push(`${established.length} of ${plural(core.length, "question")} confirmed`);
  return facts;
}

export function minutes(seconds) {
  const value = Math.max(0, Math.round((seconds || 0) / 60));
  return value < 1 ? "under a minute" : `${value} min`;
}

/**
 * The clock line for a running job. An estimate, when the run has one, is what the person
 * wants to know: how long is left on this machine. Without one (the model has never answered
 * here before, and the run has not made a call yet) the run's limit is the honest answer.
 */
export function runClock(progress, live = true) {
  if (!progress) return "";
  const elapsed = minutes(progress.elapsed_seconds);
  if (!live) return `ran for ${elapsed}`;
  const left = progress.remaining_seconds;
  if (left !== null && left !== undefined) {
    return left < 60 ? `${elapsed} so far, almost done` : `${elapsed} so far, about ${minutes(left)} left`;
  }
  return progress.ceiling_seconds > 0 ? `${elapsed} of up to ${minutes(progress.ceiling_seconds)}` : "";
}

/** Models that can write research answers: enabled, and not an embedding-only model. */
export function researchCapable(models) {
  return (models || []).filter(
    (model) => model.enabled !== false && !model.supports_embeddings && !/embed/i.test(model.model_name || ""),
  );
}

/** A mode's expected duration on this machine, for the depth picker; empty when unmeasured. */
export function modeEstimate(estimates, depth) {
  const seconds = estimates?.modes?.[depth]?.seconds;
  return seconds === null || seconds === undefined ? "" : `about ${minutes(seconds)}`;
}

/** Whether a target is one subject's share of a question asked of several. */
export function plannedChild(plan, targetId) {
  const target = (plan?.targets || []).find((item) => item.id === targetId);
  return Boolean(target?.parent_id);
}

/**
 * Evidence-grounded research.
 *
 * The run is watched, not waited on: the poll lives in an effect keyed on the open run, so
 * a long deep run can be cancelled while history stays browsable. What comes back is shown
 * as what it is: the verified report, the evidence its claims actually cite, the sources
 * that were used or set aside (with the reason), and the plan with how well each research
 * question ended up covered.
 */
export default function Research({ opens = null, onOpenNote, onOpenAiSettings, memoryEnabled, memoryIncognito }) {
  const [question, setQuestion] = useState("");
  const [depth, setDepth] = useState("standard");
  //: Set once the person picks a depth, so the default below never overrides it.
  const depthChosenRef = useRef(false);
  const [preview, setPreview] = useState(null);
  const [planning, setPlanning] = useState(false);

  const [runs, setRuns] = useState([]);
  //: Whether the list has been read, so an empty page is never mistaken for an empty list.
  const [listed, setListed] = useState(false);
  const [activeId, setActiveId] = useState(null);
  const [run, setRun] = useState(null);
  const [starting, setStarting] = useState(false);
  const [tab, setTab] = useState("report");
  const [error, setError] = useState("");
  const [savedNote, setSavedNote] = useState(null);
  const [composing, setComposing] = useState(true);
  const [confirmClear, setConfirmClear] = useState(false);
  const [estimates, setEstimates] = useState(null);
  //: The preview plan as the person has edited it; sent with the run when present.
  const [draftPlan, setDraftPlan] = useState(null);
  const [models, setModels] = useState([]);
  const [researchModelId, setResearchModelId] = useState("");
  const [savingModel, setSavingModel] = useState(false);
  //: The history row waiting for its delete to be confirmed.
  const [confirmDelete, setConfirmDelete] = useState(null);
  //: Bumped to restart watching the open run (re-opening it, say).
  const [watchNonce, setWatchNonce] = useState(0);
  //: Shown while polling is failing and being retried; cleared once it recovers.
  const [pollWarning, setPollWarning] = useState("");
  const questionRef = useRef(null);
  //: The heading of what is on screen, which takes the focus when that changes.
  const headingRef = useRef(null);
  //: The plan preview in flight, so it can be cancelled or ignored once the question changes.
  const planRequest = useRef(null);

  const loadRuns = useCallback(async () => {
    try {
      setRuns((await api.researchList(40)).jobs || []);
      setListed(true);
    } catch (err) {
      setError(err.message);
    }
  }, []);

  useEffect(() => {
    loadRuns();
  }, [loadRuns]);

  // On a computer where the research model is Light (Settings → Performance), a run starts
  // in Quick. Only the default changes: Standard and Deep keep their full depth when picked.
  useEffect(() => {
    let alive = true;
    api.performance("research")
      .then((state) => {
        if (alive && !depthChosenRef.current && state?.inference?.tier === "light") setDepth("quick");
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  // Re-read whenever the composer opens: every finished run refines this machine's measured
  // pace, so the picker's estimates improve as Neo is used.
  const loadEstimates = useCallback(async () => {
    try {
      setEstimates(await api.researchEstimates());
    } catch {
      setEstimates(null);
    }
  }, []);

  useEffect(() => {
    if (!composing) return undefined;
    let alive = true;
    loadEstimates();
    Promise.all([api.llmModels(), api.llmRoutes()])
      .then(([modelList, routeList]) => {
        if (!alive) return;
        setModels(researchCapable(modelList.models || []));
        const route = (routeList.routes || []).find((item) => item.route_name === "research");
        setResearchModelId(route?.model_id || "");
      })
      .catch(() => alive && setModels([]));
    return () => {
      alive = false;
    };
  }, [composing, loadEstimates]);

  async function chooseModel(modelId) {
    const model = models.find((item) => item.id === modelId);
    if (!model || modelId === researchModelId) return;
    setSavingModel(true);
    setError("");
    try {
      await api.updateLlmRoute("research", { provider_id: model.provider_id, model_id: model.id });
      setResearchModelId(model.id);
      await loadEstimates();
    } catch (err) {
      setError(err.message || "Could not switch the research model.");
    } finally {
      setSavingModel(false);
    }
  }

  async function deleteRun(jobId) {
    setConfirmDelete(null);
    try {
      await api.researchDelete(jobId);
      if (jobId === activeId) {
        setActiveId(null);
        setRun(null);
        setComposing(true);
      }
      await loadRuns();
    } catch (err) {
      setError(err.message || "Could not delete that run.");
    }
  }

  // The open run is watched until it ends. While it runs, the light status endpoint is polled
  // and the full job (sources, evidence, trace) is fetched only when the run has moved on, so
  // watching never competes with a slow machine's model for the database. A failed poll -- a
  // restart, a busy database -- is retried with backoff instead of leaving the run looking
  // stuck; re-opening the run starts a fresh watch.
  useEffect(() => {
    if (!activeId) return undefined;
    let alive = true;
    let handle = null;
    let failures = 0;
    let lastKey = "";
    let lastFull = 0;
    async function tick() {
      try {
        const status = lastKey ? await api.researchStatus(activeId) : null;
        const key = status ? `${status.status}|${status.progress_percent}|${status.current_step}` : "";
        const stale = Date.now() - lastFull > 15000;
        if (!status || key !== lastKey || stale || TERMINAL.has(status.status)) {
          const job = await api.researchJob(activeId);
          if (!alive) return;
          setRun(job);
          lastFull = Date.now();
          lastKey = `${job.status}|${job.progress_percent}|${job.current_step}`;
          if (TERMINAL.has(job.status)) {
            setPollWarning("");
            loadRuns();
            return;
          }
        }
        failures = 0;
        if (alive) setPollWarning("");
      } catch (err) {
        if (!alive) return;
        failures += 1;
        setPollWarning(
          `Lost contact with Neo while watching this run (${err.message || "request failed"}). Trying again.`,
        );
      }
      handle = setTimeout(tick, Math.min(15000, 2000 * 2 ** Math.min(failures, 3)));
    }
    tick();
    return () => {
      alive = false;
      if (handle) clearTimeout(handle);
    };
  }, [activeId, watchNonce, loadRuns]);

  const live = Boolean(run && !TERMINAL.has(run.status));
  const sources = useMemo(() => run?.sources || [], [run]);
  const evidence = useMemo(() => run?.evidence || [], [run]);
  const claims = useMemo(() => run?.claims || [], [run]);
  const trace = run?.trace || null;
  const cloud = trace?.diagnostics?.inference?.cloud || "";
  const metrics = run?.metadata?.metrics || null;
  const legacy = Boolean(run?.legacy && Object.keys(run.legacy).length);

  const accepted = useMemo(() => evidence.filter((item) => item.status === "accepted"), [evidence]);
  const reviewed = useMemo(() => sources.filter(isReviewed), [sources]);
  const targetStates = useMemo(() => trace?.target_states || [], [trace]);
  const openQuestions = metrics?.open_gaps ?? 0;

  const [phaseLabel, latest] = useMemo(() => phaseOf(run), [run]);
  const completion = useMemo(() => completionOf(run), [run]);
  const facts = useMemo(() => heroFacts(run, metrics, targetStates), [run, metrics, targetStates]);
  // The report's own title: the question with request phrasing dropped ("research on X" → "X").
  const reportTitle = useMemo(() => tidyTitle(parseReport(run?.report).title), [run?.report]);
  const failed = run?.status === "failed";
  const confidence = failed ? "" : run?.metadata?.confidence || "";
  // It ended before it read a page: why, and the plan where there was one, is all there is to show.
  const unread = failed && !legacy && !sources.length && !evidence.length;
  const nothing = unread && !run.plan;

  const stages = useMemo(() => stagesOf(run), [run]);
  const soFar = [
    latest?.core_targets ? `${latest.core_established} of ${plural(latest.core_targets, "main question")} settled` : "",
    plural((run?.generated_queries || []).length, "search").replace("searchs", "searches"),
    `${plural(reviewed.length, "page")} read`,
    `${plural(accepted.length, "passage")} kept`,
    openQuestions ? `${plural(openQuestions, "question")} still open` : "",
  ].filter(Boolean);

  function stopPlanning() {
    planRequest.current?.controller.abort();
    planRequest.current = null;
    setPlanning(false);
    // Stop it on the server too, so it stops holding the model.
    api.researchPlanCancel().catch(() => {});
  }

  async function previewPlan() {
    if (planRequest.current) {
      // A second press while planning cancels it.
      stopPlanning();
      return;
    }
    if (!question.trim()) return;
    const asked = { question, depth, controller: new AbortController() };
    planRequest.current = asked;
    setPlanning(true);
    setError("");
    try {
      const plan = await api.researchPlan({ question, depth, timezone: HERE }, asked.controller.signal);
      // A plan answers the question it was made for: ignore one for a question since edited.
      if (planRequest.current !== asked) return;
      setPreview(plan);
      setDraftPlan(structuredClone(plan));
    } catch (err) {
      if (err?.name === "AbortError" || planRequest.current !== asked) return;
      setError(err.message || "Could not create a research plan.");
    } finally {
      if (planRequest.current === asked) {
        planRequest.current = null;
        setPlanning(false);
      }
    }
  }

  async function start() {
    if (!question.trim() || starting) return;
    setStarting(true);
    setError("");
    setSavedNote(null);
    try {
      const started = await api.researchStart({
        query: question,
        depth,
        timezone: HERE,
        memory_enabled: memoryEnabled,
        incognito: memoryIncognito,
        // The reviewed plan, as edited; without one the run plans for itself.
        ...(draftPlan ? { plan: draftPlan } : {}),
      });
      setQuestion("");
      setPreview(null);
      setDraftPlan(null);
      setRun(null);
      setActiveId(started.job_id);
      setComposing(false);
      setTab("report");
      focusHeading();
      await loadRuns();
    } catch (err) {
      setError(err.message || "Research run failed to start.");
    } finally {
      setStarting(false);
    }
  }

  async function cancel() {
    if (!activeId) return;
    try {
      await api.researchCancel(activeId);
    } catch (err) {
      setError(err.message);
    }
  }

  // The row that was pressed is gone with the list, so the focus goes to the new heading.
  function focusHeading() {
    window.requestAnimationFrame(() => headingRef.current?.focus({ preventScroll: true }));
  }

  function open(id) {
    setError("");
    setSavedNote(null);
    setComposing(false);
    if (id !== activeId) setRun(null);
    setTab("report");
    setActiveId(id);
    // Re-opening the run already open restarts watching it.
    setWatchNonce((value) => value + 1);
    focusHeading();
  }

  // Chosen in the list of what is running: { id }, new each time.
  useEffect(() => {
    if (opens) open(opens.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- each choice is opened once
  }, [opens]);

  async function saveToNote() {
    if (!run) return;
    setError("");
    try {
      setSavedNote(await api.researchSaveToNote(run.id, { title: run.user_query, tags: ["research"] }));
    } catch (err) {
      setError(err.message || "Could not save this report as a note.");
    }
  }

  async function clearHistory() {
    setConfirmClear(false);
    try {
      await api.researchClear();
      setActiveId(null);
      setRun(null);
      setComposing(true);
      await loadRuns();
    } catch (err) {
      setError(err.message);
    }
  }

  function showStart() {
    setComposing(true);
    setActiveId(null);
    setRun(null);
    setPreview(null);
    setDraftPlan(null);
    setSavedNote(null);
    setError("");
    focusHeading();
  }

  function newRun(again = "") {
    showStart();
    setQuestion(again);
    window.requestAnimationFrame(() => questionRef.current?.focus());
  }

  const linkedEvidence = useMemo(() => {
    const ids = new Set(claims.flatMap((claim) => claim.evidence_ids || []));
    return accepted.filter((item) => ids.has(item.id));
  }, [claims, accepted]);

  const tabs = [
    ["report", "Report", 0],
    // While running there are no claims yet, so the count is the evidence accepted so far.
    ["evidence", "Evidence", live ? accepted.length : linkedEvidence.length],
    ["sources", "Sources", reviewed.length],
    ["plan", "Plan", (run?.plan?.targets || []).filter((t) => !t.parent_id).length],
  ].filter(([value]) => !unread || value === "plan");
  const shown = unread ? "plan" : tab;

  const depthLabel = DEPTHS.find(([value]) => value === depth)?.[1] || depth;
  const messages = (
    <>
      {error && (
        <div className="neo-error rs-message" role="alert">
          <span>{error}</span>
          <button type="button" className="rs-icon" onClick={() => setError("")} aria-label="Dismiss">
            <Icon name="close" />
          </button>
        </div>
      )}

      {pollWarning && <p className="rs-notice rs-message" role="status">{pollWarning}</p>}

      {savedNote && (
        <p className="rs-notice rs-message" role="status">
          <span>{savedNote.already_saved ? "Already saved as a note." : "Saved as a note."}</span>
          {onOpenNote && (
            <button type="button" className="rs-link" onClick={() => onOpenNote(savedNote.note.id)}>Open note</button>
          )}
        </p>
      )}
    </>
  );

  if (composing) {
    return (
      <div className="ws-panel rs">
        <div className="rs-inner">
          <h1 ref={headingRef} tabIndex={-1}>Research</h1>
          <p className="rs-lead">
            Neo searches the web and reads what it finds, keeps what answers your question, and writes a
            report. It says which sources it used, and what it could not confirm.
          </p>
          <FeatureNotice feature="research" className="rs-message" onOpen={onOpenAiSettings} />
          {messages}

          <form
            className="rs-ask"
            onSubmit={(event) => {
              event.preventDefault();
              start();
            }}
          >
            <label htmlFor="rs-question">What do you want to know?</label>
            <textarea
              id="rs-question"
              ref={questionRef}
              value={question}
              onChange={(event) => {
                setQuestion(event.target.value);
                // A plan answers the question it was made for; a new question needs a new one.
                if (planRequest.current) stopPlanning();
                if (draftPlan) {
                  setPreview(null);
                  setDraftPlan(null);
                }
              }}
              onKeyDown={(event) => {
                if (
                  (event.metaKey || event.ctrlKey)
                  && event.key === "Enter"
                  && estimates?.search_enabled !== false
                ) {
                  start();
                }
              }}
              placeholder="A comparison, a decision, how something works, what the evidence says"
              rows={3}
            />
            {listed && !runs.length && !question && (
              <div className="rs-examples" role="group" aria-label="Examples">
                {EXAMPLES.map((text) => (
                  <button key={text} type="button" onClick={() => { setQuestion(text); questionRef.current?.focus(); }}>
                    {text}
                  </button>
                ))}
              </div>
            )}

            <div className="rs-depths" role="radiogroup" aria-labelledby="rs-depths-label">
              <p id="rs-depths-label">How thorough</p>
              {DEPTHS.map(([value, label, detail]) => (
                <label key={value} className={`rs-depth ${depth === value ? "on" : ""}`.trim()}>
                  <input
                    type="radio"
                    name="rs-depth"
                    value={value}
                    checked={depth === value}
                    onChange={() => {
                      depthChosenRef.current = true;
                      setDepth(value);
                    }}
                  />
                  <strong>{label}</strong>
                  <span>{detail}</span>
                  <em>{modeEstimate(estimates, value)}</em>
                </label>
              ))}
            </div>

            {draftPlan && (
              <PlanEditor
                plan={draftPlan}
                caps={estimates?.modes?.[depth]?.caps}
                depthLabel={depthLabel}
                onChange={setDraftPlan}
                onReset={() => setDraftPlan(structuredClone(preview))}
              />
            )}

            {estimates?.search_enabled === false && (
              <p className="rs-warn">
                Web search is turned off, so there is nothing to research with. Turn it on in Settings, then come back.
              </p>
            )}

            <div className="rs-ask-foot">
              <button
                className="neo-button primary"
                type="submit"
                title="Command or Ctrl and Enter"
                disabled={starting || !question.trim() || estimates?.search_enabled === false}
              >
                {starting ? "Starting" : draftPlan ? "Start with this plan" : "Start research"}
              </button>
              <button
                className="neo-button"
                type="button"
                disabled={!planning && !question.trim()}
                onClick={previewPlan}
              >
                {planning ? "Stop planning" : draftPlan ? "Plan again" : "See the plan first"}
              </button>
              {models.length > 0 && (
                <label className="rs-model">
                  <span>Written by</span>
                  <select
                    value={researchModelId}
                    disabled={savingModel}
                    onChange={(event) => chooseModel(event.target.value)}
                    aria-label="Which AI does the research"
                  >
                    {!models.some((item) => item.id === researchModelId) && <option value="">Choose an AI</option>}
                    {models.map((item) => (
                      <option key={item.id} value={item.id}>
                        {item.display_name && item.display_name !== item.model_name ? item.display_name : modelTitle(item.model_name)}
                      </option>
                    ))}
                  </select>
                </label>
              )}
            </div>
            {planning && <p className="rs-planning" role="status">Working out which questions to settle. This can take a minute.</p>}
          </form>

          <section className="rs-past">
            <header>
              <h2>Earlier research</h2>
              {runs.length > 0 && (
                confirmClear ? (
                  <span className="rs-confirm">
                    <span>Delete all of it?</span>
                    <button type="button" className="neo-button" onClick={() => setConfirmClear(false)}>Keep</button>
                    <button type="button" className="neo-button danger" onClick={clearHistory}>Delete all</button>
                  </span>
                ) : (
                  <button type="button" className="rs-link" onClick={() => setConfirmClear(true)}>Delete all</button>
                )
              )}
            </header>
            {runs.length ? (
              <ul>
                {runs.map((item) => {
                  const ending = endingOf(item);
                  return (
                    <li key={item.id}>
                      <button type="button" className="rs-past-open" onClick={() => open(item.id)}>
                        <strong>{item.user_query}</strong>
                        <span className="rs-facts">
                          {ending && (
                            <span className={TERMINAL.has(item.status) ? "" : "live"}>{ending}</span>
                          )}
                          <span>{relativeTime(item.created_at)}</span>
                          <span>{DEPTHS.find(([value]) => value === item.depth)?.[1] || words(item.depth)}</span>
                        </span>
                      </button>
                      {confirmDelete === item.id ? (
                        <span className="rs-confirm">
                          <button type="button" className="neo-button" autoFocus onClick={() => setConfirmDelete(null)}>Keep</button>
                          <button type="button" className="neo-button danger" onClick={() => deleteRun(item.id)}>
                            {TERMINAL.has(item.status) ? "Delete" : "Stop and delete"}
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="rs-icon"
                          aria-label={`Delete research: ${item.user_query}`}
                          title="Delete"
                          onClick={() => setConfirmDelete(item.id)}
                        >
                          <Icon name="trash" />
                        </button>
                      )}
                    </li>
                  );
                })}
              </ul>
            ) : listed && (
              <p className="rs-quiet">Your reports are kept here, so you can come back to them.</p>
            )}
          </section>
        </div>
      </div>
    );
  }

  const title = run ? (!live && reportTitle) || run.user_query : runs.find((item) => item.id === activeId)?.user_query;
  return (
    <div className="rs rs-reading">
      <header className="rs-bar">
        <button className="rs-back" type="button" onClick={showStart}>
          <Icon name="back" />
          All research
        </button>
        {live && <button className="neo-button" type="button" onClick={cancel}>Stop</button>}
        {run?.report && run.status === "completed" && (
          <button className="neo-button" type="button" onClick={saveToNote}>Save as note</button>
        )}
        <button className="neo-button" type="button" onClick={() => newRun()}>New question</button>
      </header>

      <div className="rs-scroll" key={activeId}>
        <article className="rs-inner">
          {messages}
          <h1 ref={headingRef} tabIndex={-1}>{title || "Research"}</h1>
          {!run ? (
            <p className="rs-quiet" role="status">Opening</p>
          ) : (
            <>
              <p className="rs-facts">
                <span>{DEPTHS.find(([value]) => value === run.depth)?.[1] || words(run.depth)}</span>
                <span>{relativeTime(run.created_at)}</span>
                {!live && runClock(latest, false) && <span>{runClock(latest, false)}</span>}
                {!live && cloud && <span>Answered online by {cloud}</span>}
                {!live && facts.map((fact) => <span key={fact}>{fact}</span>)}
              </p>
              {!live && (confidence || (completion && completion[0] !== "Complete")) && (
                <p className="rs-standing">
                  {confidence && (
                    <button
                      type="button"
                      className={`rs-conf ${confidence}`}
                      title="Why Neo says so"
                      onClick={() => {
                        setTab("report");
                        window.requestAnimationFrame(revealAbout);
                      }}
                    >
                      {confidence[0].toUpperCase() + confidence.slice(1)} confidence
                    </button>
                  )}
                  {completion && completion[0] !== "Complete" && <span>{completion[0]}</span>}
                </p>
              )}

              {live && (
                <section className="rs-now" aria-label="What Neo is doing">
                  <ol>
                    {stages.filter((label) => label !== (STEPS[phaseLabel] || phaseLabel)).map((label) => (
                      <li key={label}><Icon name="check" /><span>{label}</span></li>
                    ))}
                    <li className="now" role="status"><i aria-hidden="true" /><span>{STEPS[phaseLabel] || phaseLabel}</span></li>
                  </ol>
                  <p className="rs-facts">
                    {runClock(latest, true) && <span>{runClock(latest, true)}</span>}
                    {soFar.map((fact) => <span key={fact}>{fact}</span>)}
                  </p>
                </section>
              )}
              {failed && (
                <section className="rs-now rs-stopped">
                  <p>{run.error || "Neo could not finish this one."}</p>
                  <button
                    type="button"
                    className="neo-button primary"
                    onClick={() => {
                      depthChosenRef.current = true;
                      if (DEPTHS.some(([value]) => value === run.depth)) setDepth(run.depth);
                      newRun(run.user_query);
                    }}
                  >
                    Ask it again
                  </button>
                </section>
              )}

              {nothing ? null : (
                <>
                  <nav className="rs-tabs" aria-label="Parts of this research">
                    {tabs.map(([value, label, count]) => (
                      <button
                        key={value}
                        type="button"
                        className={`rs-tab ${shown === value ? "on" : ""}`.trim()}
                        aria-current={shown === value ? "true" : undefined}
                        onClick={() => setTab(value)}
                      >
                        {label}
                        {count > 0 && <em>{count}</em>}
                      </button>
                    ))}
                  </nav>

                  {shown === "report" && (
                    run.report ? (
                      <ResearchReport markdown={run.report} />
                    ) : (
                      <Placeholder>
                        {live ? "The report comes last, once every statement has been checked. Until then, Evidence and Sources show what Neo has found." : "There is no report for this one."}
                      </Placeholder>
                    )
                  )}

                  {shown === "evidence" && (
                    legacy ? (
                      <Placeholder>This one is from before Neo kept its evidence. Only the report is here.</Placeholder>
                    ) : (
                      <EvidenceView plan={run.plan} evidence={accepted} linked={linkedEvidence} claims={claims} sources={sources} live={live} states={targetStates} />
                    )
                  )}

                  {shown === "sources" && (
                    legacy ? (
                      <Placeholder>This one is from before Neo kept a list of its sources.</Placeholder>
                    ) : (
                      <SourcesView sources={sources} live={live} />
                    )
                  )}

                  {shown === "plan" && (
                    run.plan ? (
                      <PlanView plan={run.plan} trace={trace} completion={unread ? null : completion} stopDetail={run.metadata?.stop_detail} />
                    ) : (
                      <Placeholder>{live ? "Neo is still working out the plan." : "No plan was kept for this one."}</Placeholder>
                    )
                  )}
                </>
              )}
            </>
          )}
        </article>
      </div>
    </div>
  );
}

function Placeholder({ children }) {
  return <p className="rs-quiet">{children}</p>;
}

/** Evidence the verified claims cite, grouped by the question it answers. */
function EvidenceView({ plan, evidence, linked, claims, sources, live, states }) {
  const [showAll, setShowAll] = useState(false);
  const items = showAll ? evidence : linked;
  const sourcesById = useMemo(() => new Map(sources.map((source) => [source.id, source])), [sources]);
  const stateById = useMemo(
    () => new Map((states || []).map((state) => [state.target_id, state])),
    [states],
  );
  const claimsByEvidence = useMemo(() => {
    const map = new Map();
    for (const claim of claims) {
      for (const id of claim.evidence_ids || []) {
        if (!map.has(id)) map.set(id, []);
        map.get(id).push(claim);
      }
    }
    return map;
  }, [claims]);

  const groups = useMemo(() => {
    const targets = plan?.targets || [];
    const known = new Set(targets.map((target) => target.id));
    const result = targets
      .map((target) => [target, items.filter((item) => item.question_id === target.id)])
      .filter(([, list]) => list.length);
    const other = items.filter((item) => !known.has(item.question_id));
    if (other.length) result.push([{ id: "other", text: "Other evidence" }, other]);
    return result;
  }, [plan, items]);

  if (!evidence.length) {
    return <Placeholder>{live ? "Neo has not kept anything yet." : "Nothing Neo read passed its checks."}</Placeholder>;
  }

  return (
    <div className="rs-groups">
      {linked.length !== evidence.length && (
        <button type="button" className="rs-link" onClick={() => setShowAll((value) => !value)}>
          {showAll ? `Show only what the report uses (${linked.length})` : `Show everything Neo kept (${evidence.length})`}
        </button>
      )}
      {!groups.length && <Placeholder>The report does not use any of it yet.</Placeholder>}
      {groups.map(([target, list]) => {
        const state = stateById.get(target.id);
        const standing = state ? SUFFICIENCY[state.sufficiency] : null;
        return (
          <section className="rs-group" key={target.id}>
            <h2>{target.text}</h2>
            {standing && (
              <p className="rs-facts">
                <span className={standing[1]}>{standing[0]}{BASIS[state.basis] ? ` ${BASIS[state.basis]}` : ""}</span>
                {ORIGIN[state.origin_status] && <span>{ORIGIN[state.origin_status]}</span>}
                {(state.reasons || []).length > 0 && <span>{state.reasons.join("; ")}</span>}
              </p>
            )}
            {list.map((item) => {
              const source = sourcesById.get(item.source_id);
              const citing = claimsByEvidence.get(item.id) || [];
              const provenance = PROVENANCE[source?.assessment?.provenance] || null;
              return (
                <figure className="rs-evidence" key={item.id}>
                  <blockquote>{item.excerpt}</blockquote>
                  {citing.length > 0 && (
                    <p>In the report: {citing.map((claim) => claim.text).join(" ")}</p>
                  )}
                  <figcaption className="rs-facts">
                    {source?.url ? (
                      <a className="rs-out" href={source.url} target="_blank" rel="noreferrer">
                        {source.title || source.host || hostOf(source.url)}
                      </a>
                    ) : (
                      <span>{source?.title || "Source"}</span>
                    )}
                    {provenance && <span className={provenance[1]}>{provenance[0]}</span>}
                    {CLAIM_FIT[item.claim_fit] && <span>{CLAIM_FIT[item.claim_fit]}</span>}
                    {(item.freshness_fit === "stale" || item.freshness_fit === "aging") && (
                      <span className="warn">{item.freshness_fit === "stale" ? "out of date" : "getting old"}</span>
                    )}
                    {item.superseded_by && <span className="warn">replaced by a newer statement</span>}
                    {item.contradiction_group && <span className="warn">other sources disagree</span>}
                  </figcaption>
                </figure>
              );
            })}
          </section>
        );
      })}
    </div>
  );
}

/** Sources split by what happened to them, with the reason for anything set aside. */
function SourcesView({ sources, live }) {
  const used = sources.filter((source) => source.used);
  const reviewedOnly = sources.filter((source) => !source.used && isReviewed(source) && !source.rejection_reason && !source.duplicate_of);
  const setAside = sources.filter((source) => !source.used && (source.rejection_reason || source.duplicate_of || !isReviewed(source)));

  if (!sources.length) {
    return <Placeholder>{live ? "Neo is still searching." : "Neo read no pages for this one."}</Placeholder>;
  }

  const sections = [
    ["Used in the report", used],
    ["Read, but not used", reviewedOnly],
    ["Set aside", setAside],
  ].filter(([, list]) => list.length);

  return (
    <div className="rs-groups">
      {sections.map(([heading, list]) => (
        <section className="rs-group" key={heading}>
          <h2>{heading}</h2>
          <ul className="rs-list">
            {list.map((source) => (
              <li key={source.id}>
                <a className="rs-out" href={source.url} target="_blank" rel="noreferrer">{source.title || source.host || source.url}</a>
                <span className="rs-facts">
                  <span>{source.host || hostOf(source.url)}</span>
                  {source.published_date && <span>{shortDate(source.published_date)}</span>}
                  {ROLE[source.assessment?.role] && <span>{ROLE[source.assessment.role]}</span>}
                  {PROVENANCE[source.assessment?.provenance] && (
                    <span className={PROVENANCE[source.assessment.provenance][1]}>{PROVENANCE[source.assessment.provenance][0]}</span>
                  )}
                  {source.duplicate_of && !/duplicate/.test(source.rejection_reason || "") && <span className="warn">copy of another source</span>}
                  {source.rejection_reason && <span className="warn">{REJECTED[source.rejection_reason] || words(source.rejection_reason)}</span>}
                  {source.http_status && !isReviewed(source) && <span className="warn">answered with error {source.http_status}</span>}
                </span>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

/** The plan: what has to be established for each aspect, and what research did about it. */
const PRIORITY = [
  ["core", "Must answer"],
  ["supporting", "Helpful"],
  ["context", "Background"],
];

/**
 * The preview plan, editable before it runs: reword a question, change how much it matters,
 * drop it, or add one. The server checks the edited plan exactly as it checks its own, so
 * this only has to be honest about what the chosen depth will research.
 */
function PlanEditor({ plan, caps, depthLabel, onChange, onReset }) {
  const dimensions = plan.decomposition?.dimensions || [];
  const targets = plan.targets || [];
  const questions = targets.filter((target) => !target.parent_id);
  const [text, setText] = useState("");
  const [dimension, setDimension] = useState(dimensions[0]?.id || "");
  const [priority, setPriority] = useState("supporting");

  const counts = Object.fromEntries(PRIORITY.map(([tier]) => [tier, questions.filter((q) => q.tier === tier).length]));
  const over = caps ? PRIORITY.filter(([tier]) => counts[tier] > (caps[tier] ?? 0)) : [];

  function update(id, patch) {
    onChange({ ...plan, targets: targets.map((target) => (target.id === id ? { ...target, ...patch } : target)) });
  }

  function remove(id) {
    onChange({ ...plan, targets: targets.filter((target) => target.id !== id && target.parent_id !== id) });
  }

  function add() {
    const value = text.trim();
    if (!value) return;
    const question = {
      id: `u${Date.now().toString(36)}`,
      text: value,
      dimension_id: dimension || dimensions[0]?.id || "m1",
      tier: priority,
      form: "single",
      subject_ids: [],
    };
    onChange({ ...plan, targets: [...targets, question] });
    setText("");
  }

  const groups = dimensions
    .map((item) => [item, questions.filter((q) => q.dimension_id === item.id)])
    .filter(([, own]) => own.length);
  const orphaned = questions.filter((q) => !dimensions.some((item) => item.id === q.dimension_id));

  function row(question) {
    return (
      <li className="rs-plan-row" key={question.id}>
        <textarea
          value={question.text}
          maxLength={300}
          rows={Math.max(1, Math.ceil((question.text || "").length / 52))}
          aria-label="Research question"
          onChange={(event) => update(question.id, { text: event.target.value })}
        />
        <select
          value={question.tier}
          aria-label="How much this question matters"
          onChange={(event) => update(question.id, { tier: event.target.value })}
        >
          {PRIORITY.map(([tier, label]) => <option key={tier} value={tier}>{label}</option>)}
        </select>
        <button type="button" className="rs-icon" aria-label="Remove this question" onClick={() => remove(question.id)}>
          <Icon name="close" />
        </button>
      </li>
    );
  }

  return (
    <section className="rs-plan-edit">
      <div className="rs-plan-edit-head">
        <h2>The plan</h2>
        <button type="button" className="rs-link" onClick={onReset}>Undo my changes</button>
        <p>These are the questions Neo will settle. Change, remove or add some. Neo follows the plan as you leave it.</p>
      </div>

      {over.length > 0 && caps && (
        <p className="rs-warn">
          {depthLabel} settles at most{" "}
          {PRIORITY.filter(([tier]) => caps[tier]).map(([tier, label]) => `${caps[tier]} marked ${label}`).join(", ")}.
          The extra ones marked {over.map(([, label]) => label).join(" and ")} will be left out.
          Choose a more thorough one above, or remove some.
        </p>
      )}

      {groups.map(([item, own]) => (
        <div className="rs-plan-part" key={item.id}>
          <h3>{capital(words(item.name))}</h3>
          <ol className="rs-plan-rows">{own.map(row)}</ol>
        </div>
      ))}
      {orphaned.length > 0 && (
        <div className="rs-plan-part">
          <h3>Other questions</h3>
          <ol className="rs-plan-rows">{orphaned.map(row)}</ol>
        </div>
      )}
      {questions.length === 0 && <p className="rs-warn">Add at least one question to research.</p>}

      <div className="rs-plan-add">
        <input
          value={text}
          maxLength={300}
          placeholder="Add a question to research"
          aria-label="New research question"
          onChange={(event) => setText(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter") {
              event.preventDefault();
              add();
            }
          }}
        />
        {dimensions.length > 1 && (
          <select value={dimension} aria-label="Aspect" onChange={(event) => setDimension(event.target.value)}>
            {dimensions.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
          </select>
        )}
        <select value={priority} aria-label="How much it matters" onChange={(event) => setPriority(event.target.value)}>
          {PRIORITY.map(([tier, label]) => <option key={tier} value={tier}>{label}</option>)}
        </select>
        <button type="button" className="neo-button" disabled={!text.trim()} onClick={add}>Add</button>
      </div>
    </section>
  );
}

function PlanView({ plan, trace, completion, stopDetail }) {
  const understanding = plan?.understanding;
  const decomposition = plan?.decomposition;
  if (!understanding || !decomposition) {
    return <Placeholder>This one is from before Neo kept its plans.</Placeholder>;
  }
  const entities = new Map(understanding.entities.map((entity) => [entity.id, entity.name]));
  const targets = plan.targets || [];
  const states = new Map((trace?.target_states || []).map((state) => [state.target_id, state]));
  const actions = trace?.actions || [];
  const steps = [...new Set(actions.map((action) => action.step))].sort((a, b) => a - b);

  function standingOf(target) {
    const state = states.get(target.id);
    if (!state) return null;
    const label = SUFFICIENCY[state.sufficiency];
    return label ? [label, state] : null;
  }

  return (
    <section className="rs-plan">
      <div>
        <h2>What Neo set out to do</h2>
        <p>
          {understanding.answer_shape || words(understanding.task_type)}
        </p>
        {completion && <p>{completion[0]}{stopDetail ? ` (${stopDetail})` : ""}</p>}
        {understanding.entities.length > 0 && (
          <p>About: {understanding.entities.map((entity) => entity.name).join(", ")}</p>
        )}
      </div>

      {(understanding.constraints.length > 0 || understanding.decision_criteria.length > 0) && (
        <div>
          <h2>What it kept in mind</h2>
          <ul className="rs-list">
            {understanding.constraints.map((item) => <li key={item.id}>{item.text}</li>)}
            {understanding.decision_criteria.map((item) => <li key={item.id}>Decide on {item.text}</li>)}
          </ul>
        </div>
      )}

      {decomposition.dimensions.map((dimension) => {
        const own = targets.filter((target) => target.dimension_id === dimension.id && !target.parent_id);
        if (!own.length) return null;
        return (
          <div key={dimension.id}>
            <h2>{capital(words(dimension.name))}</h2>
            <ul className="rs-list">
              {own.map((target) => {
                const standing = standingOf(target);
                const children = targets.filter((item) => item.parent_id === target.id);
                return (
                  <li key={target.id}>
                    {target.text}
                    <span className="rs-facts">
                      {standing && (
                        <span className={standing[0][1]}>
                          {standing[0][0]}
                          {BASIS[standing[1].basis] ? ` ${BASIS[standing[1].basis]}` : ""}
                        </span>
                      )}
                      <span>{PRIORITY.find(([tier]) => tier === target.tier)?.[1] || target.tier}</span>
                      {SETTLED_BY[target.profile?.authority_kind] && <span>{SETTLED_BY[target.profile.authority_kind]}</span>}
                      {target.profile?.recency?.kind && target.profile.recency.kind !== "timeless" && (
                        <span>{words(target.profile.recency.kind)}</span>
                      )}
                      {children.map((child) => {
                        const childStanding = standingOf(child);
                        const name = entities.get(child.subject_ids?.[0]) || child.subject_ids?.[0];
                        if (!childStanding) return null;
                        return (
                          <span key={child.id} className={childStanding[0][1]}>
                            {name}: {childStanding[0][0].toLowerCase()}
                          </span>
                        );
                      })}
                    </span>
                  </li>
                );
              })}
            </ul>
          </div>
        );
      })}

      {actions.length > 0 && (
        <div>
          <h2>What Neo searched for</h2>
          <ol className="rs-list">
            {steps.flatMap((step) => actions.filter((action) => action.step === step)).map((action) => (
              <li key={action.id}>
                {action.query || "Opened a page that another source pointed to"}
                <span className="rs-facts">
                  {steps.length > 1 && <span>step {action.step}</span>}
                  <span>{words(action.intent)}</span>
                  {action.vertical && action.vertical !== "web" && <span>{action.vertical}</span>}
                </span>
              </li>
            ))}
          </ol>
        </div>
      )}
    </section>
  );
}
