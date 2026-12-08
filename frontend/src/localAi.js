/**
 * Neo's built-in AI, as the screens see it: one store for the setup, every download and
 * the engine's install.
 *
 * The server owns all of it. Downloads belong to the computer and go on without this page,
 * so the store only reads the state and follows it. There is one live connection, and only
 * while something is being downloaded and the page is visible.
 *
 * Once the model a profile asked for is here, the store asks the server to finish: the
 * model answers once and becomes the chat model. The server refuses if another model was
 * chosen meanwhile, so a page left open can never overrule a later choice.
 */

import { api } from "./api.js";

const WORKING = new Set(["queued", "downloading", "verifying"]);
const RECONNECT_MS = 3000;
//: How often to look whether an interrupted download has carried on by itself.
const LOOK_AGAIN_MS = 10000;

// -- words and numbers ------------------------------------------------------------------

export function size(bytes) {
  const value = Number(bytes) || 0;
  if (value >= 99.5e9) return `${Math.round(value / 1e9)} GB`;
  if (value >= 1e9) return `${(value / 1e9).toFixed(1)} GB`;
  return `${Math.round(value / 1e6)} MB`;
}

export function timeLeft(seconds) {
  if (!Number.isFinite(seconds)) return "";
  if (seconds < 60) return "less than a minute left";
  const minutes = Math.round(seconds / 60);
  if (minutes < 90) return `about ${minutes} minute${minutes === 1 ? "" : "s"} left`;
  const hours = Math.round(minutes / 30) / 2;
  return `about ${hours} hours left`;
}

/** Whether the browser is on the computer Neo runs on. */
export function onThisComputer(hostname = globalThis.location?.hostname ?? "localhost") {
  return hostname === "localhost" || hostname.endsWith(".localhost") || hostname === "[::1]"
    || hostname.startsWith("127.");
}

/** "This computer" means another machine when Neo is opened from a phone. */
export function placed(text, here = onThisComputer()) {
  if (here) return text;
  return String(text ?? "")
    .replaceAll("This computer", "The computer Neo runs on")
    .replaceAll("this computer", "the computer Neo runs on");
}

// -- what is going on ---------------------------------------------------------------------

function download(status, modelId) {
  return (status?.downloads || []).find((item) => item.model_id === modelId && item.state !== "cancelled");
}

/**
 * The setup as one thing: how far it is, and what it needs.
 *
 * `state` is `idle`, `working`, `waiting` (stopped, carries on by itself), `stopped`
 * (needs a press), `finish` (all here) or `done`. The memory search model is not counted:
 * chat does not wait for it.
 */
export function progressOf(status) {
  const model = status?.model;
  if (!status?.enabled || !model) {
    return { state: status?.chat?.ready ? "done" : "idle", percent: 0, message: "" };
  }
  const item = download(status, model.id);
  const engine = status.install || {};
  const engineHere = status.engine === "ready" || engine.state === "done";
  const engineTotal = engineHere ? 0 : Number(engine.total) || 0;
  const installed = model.installed || item?.state === "installed";
  const total = model.bytes + engineTotal;
  const done = (installed ? model.bytes : item?.done || 0) + (engineHere ? 0 : Number(engine.done) || 0);
  const shared = {
    item, installed, engineHere, done, total,
    percent: total ? Math.min(99, Math.floor((100 * done) / total)) : 0,
    speed: item?.bytes_per_second || null,
    secondsLeft: item?.bytes_per_second ? (total - done) / item.bytes_per_second : null,
  };
  if (installed && engineHere) return { ...shared, state: "finish", percent: 99, message: "" };
  if (!engineHere && (engine.state === "failed" || engine.state === "cancelled" || (installed && engine.state !== "running"))) {
    return {
      ...shared, state: "stopped", retry: "engine",
      message: engine.error || "Neo's AI software is not installed yet.",
    };
  }
  if (!installed && !item) {
    return { ...shared, state: "stopped", retry: "model", message: "The download is no longer there." };
  }
  if (!installed && !WORKING.has(item.state)) {
    const state = item.resumes_itself ? "waiting" : "stopped";
    return { ...shared, state, retry: item.state === "failed" ? "model" : "resume", message: item.message };
  }
  return { ...shared, state: "working", message: item?.message || "" };
}

/** What the sidebar and the message box need to know. Changes rarely on purpose. */
export function summaryOf({ status, finishing, outcome }) {
  if (!status?.enabled) return { enabled: false };
  const { state } = progressOf(status);
  const busy = !["idle", "done"].includes(state);
  return {
    enabled: true,
    firstRun: Boolean(status.first_run),
    chatReady: Boolean(status.chat?.ready),
    why: status.chat?.why || "",
    busy,
    card: busy || finishing || Boolean(outcome),
  };
}

function busyWith(status) {
  return status?.install?.state === "running" || (status?.downloads || []).some((item) => WORKING.has(item.state));
}

// -- the store ------------------------------------------------------------------------------

export function createLocalAi(calls = api, page = globalThis.document) {
  //: `outcome` is how the last setup ended, until it is looked at: ready, kept or failed.
  let state = { status: null, finishing: false, outcome: null, reconnecting: false };
  const listeners = new Set();
  const modelListeners = new Set();
  let events = null;
  let timer = null;
  let asked = 0;
  //: What was already tried to finish, so a failure is not repeated without being asked.
  let triedFor = null;
  //: Counts the profiles this page has had, so an answer for one never reaches the next.
  let person = 0;

  function set(change) {
    state = { ...state, ...change };
    for (const listener of [...listeners]) listener();
  }

  function close() {
    events?.close();
    events = null;
    clearTimeout(timer);
    timer = null;
  }

  function refreshIn(delay) {
    timer = setTimeout(() => {
      timer = null;
      refresh();
    }, delay);
  }

  function follow() {
    const watched = listeners.size > 0 && !page?.hidden && state.status?.enabled;
    if (!watched || !busyWith(state.status)) {
      close();
      if (watched && (state.status.downloads || []).some((item) => item.resumes_itself)) refreshIn(LOOK_AGAIN_MS);
      return;
    }
    if (events || timer) return;
    events = calls.localAiEvents();
    events.onmessage = (event) => {
      const { downloads, install } = JSON.parse(event.data);
      set({ status: { ...state.status, downloads, install }, reconnecting: false });
    };
    events.addEventListener("end", () => {
      close();
      refresh();
    });
    events.onerror = () => {
      close();
      set({ reconnecting: true });
      refreshIn(RECONNECT_MS);
    };
  }

  /** Read everything again. An older answer never replaces a newer one. */
  async function refresh() {
    const ticket = ++asked;
    try {
      const status = await calls.localAi();
      if (ticket !== asked) return;
      accept(status);
    } catch {
      if (ticket !== asked || !state.status) return;
      set({ reconnecting: true });
      if (!timer && listeners.size) refreshIn(RECONNECT_MS);
    }
  }

  function accept(status) {
    asked += 1;
    set({ status, reconnecting: false });
    follow();
    if (status.stage === "finish" && triedFor !== status.model?.id) finish();
  }

  async function finish(change = false) {
    if (state.finishing) return;
    const asking = person;
    triedFor = state.status?.model?.id ?? null;
    set({ finishing: true, outcome: null });
    try {
      const status = await calls.localAiFinish(change);
      if (asking !== person) return;
      const { result } = status;
      set({ finishing: false, outcome: result === "waiting" ? null : { result, name: state.status?.model?.name, kept: status.kept, seconds: status.seconds } });
      if (result === "waiting") triedFor = null;
      accept(status);
      if (result === "ready") for (const listener of [...modelListeners]) listener();
    } catch (error) {
      if (asking === person) set({ finishing: false, outcome: { result: "failed", message: error.message } });
    }
  }

  /** Run something that changes the state, then show what it led to. */
  async function change(call) {
    const asking = person;
    const answer = await call();
    if (asking !== person) return answer;
    // Only the whole setup has "enabled"; an engine install has a stage of its own.
    if (answer && "enabled" in answer) accept(answer);
    else await refresh();
    return answer;
  }

  function onVisible() {
    if (page.hidden) follow();
    else refresh();
  }

  return {
    get: () => state,
    subscribe(listener) {
      listeners.add(listener);
      if (listeners.size === 1) page?.addEventListener("visibilitychange", onVisible);
      follow();
      return () => {
        listeners.delete(listener);
        if (!listeners.size) {
          page?.removeEventListener("visibilitychange", onVisible);
          close();
        }
      };
    },
    /** Called when setup has made another model the chat model. */
    onModel(listener) {
      modelListeners.add(listener);
      return () => modelListeners.delete(listener);
    },
    accept,
    refresh,
    finish,
    start(modelId, options) {
      triedFor = null;
      set({ outcome: null });
      return change(() => calls.localAiSetup(modelId, options));
    },
    act: (id, action) => change(() => calls.localAiDownload(id, action)),
    installEngine: () => change(() => calls.localAiEngineInstall()),
    later: () => change(() => calls.localAiLater()),
    autoResume: (on) => change(() => calls.localAiAutoResume(on)),
    seen: () => state.outcome && set({ outcome: null }),
    /** Another profile: nothing of this one may stay on the page. */
    reset() {
      asked += 1;
      person += 1;
      triedFor = null;
      close();
      set({ status: null, finishing: false, outcome: null, reconnecting: false });
    },
    /** Stop waiting for the model, and delete what was downloaded of it. */
    async cancel() {
      const { status } = state;
      const asking = person;
      // Memory search came along with the model, so without one it stops too.
      const wanted = [status?.model?.id, status?.chat?.ready ? null : status?.helper?.id];
      await calls.localAiForget();
      for (const item of wanted.map((id) => id && download(status, id))) {
        if (asking === person && item && item.state !== "installed") await calls.localAiDownload(item.id, "cancel").catch(() => {});
      }
      if (asking !== person) return;
      set({ outcome: null });
      await refresh();
    },
  };
}

export const localAi = createLocalAi();
