/** The model on its way from Ollama. Neo downloads it; any page can look, leave and come back. */
import { useSyncExternalStore } from "react";

import { api } from "./api.js";

const STATUS = { done: "done", error: "failed", cancelled: "cancelled", needs_engine: "needs_engine", manual_only: "failed" };

/** One event of the download as the page keeps it. */
export function installState(id, event) {
  return {
    id,
    attempt: event.attempt,
    status: STATUS[event.type] ?? "working",
    message: event.message || "",
    percent: typeof event.percent === "number" ? event.percent : undefined,
    downloadUrl: event.download_url,
  };
}

export function createModelInstall(calls = api) {
  let state = null;
  let reading = null;
  const listeners = new Set();
  const ready = new Set();

  function tell(next) {
    state = next;
    for (const listener of listeners) listener();
  }

  function hear(id, event) {
    const next = installState(id, event);
    // What is said about cancelling stays under the progress.
    tell(next.status === "working" ? { ...next, cancelling: state?.cancelling, problem: state?.problem } : next);
  }

  async function follow(id, join) {
    const mine = new AbortController();
    reading = mine;
    try {
      await join((event) => { if (reading === mine) hear(id, event); }, mine.signal);
      if (reading === mine && state.status === "working") throw new Error("The download broke off. Try again.");
    } catch (error) {
      if (reading === mine) tell({ id, status: "failed", message: error.message || "The setup did not finish." });
    } finally {
      if (reading === mine) reading = null;
    }
    if (state?.id === id && state.status === "done") for (const call of ready) call();
  }

  return {
    getState: () => state,
    subscribe(listener) { listeners.add(listener); return () => listeners.delete(listener); },
    /** `call` runs when a model is there and Neo uses it. */
    whenReady(call) { ready.add(call); return () => ready.delete(call); },
    start(id) {
      if (reading) return Promise.resolve();
      tell({ id, status: "working", message: "Starting", percent: 0 });
      return follow(id, (onEvent, signal) => calls.installLocalModel(id, onEvent, signal));
    },
    /** After a reload: join what is under way, or hear how it ended. */
    async resume() {
      if (reading || state) return;
      const found = await calls.localModelInstall().catch(() => null);
      if (!found?.model_id || reading || state) return;
      tell(installState(found.model_id, { ...found.event, attempt: found.attempt }));
      if (found.running) await follow(found.model_id, (onEvent, signal) => calls.followLocalModel(found.attempt, onEvent, signal));
      else if (state.status === "done") for (const call of ready) call();
    },
    /** Says so only when Neo has: gigabytes may go on behind a page that lost the line. */
    async cancel() {
      if (state?.status !== "working" || state.cancelling) return;
      const { id, attempt } = state;
      const mine = reading;
      tell({ ...state, cancelling: true, problem: "" });
      let problem = "It is here already and is being set up, so it cannot be cancelled now.";
      let stopped = false;
      try {
        stopped = (await calls.cancelLocalModelInstall(id, attempt)).cancelled;
      } catch {
        problem = "Neo did not answer, so the download may still go on. Try again.";
      }
      // It ended by itself, or another one runs by now.
      if (reading !== mine || state.status !== "working") return;
      if (!stopped) {
        tell({ ...state, cancelling: false, problem });
        return;
      }
      reading?.abort();
      reading = null;
      tell({ id, status: "cancelled", message: "Download cancelled." });
    },
  };
}

export const modelInstall = createModelInstall();

export function useModelInstall() {
  return useSyncExternalStore(modelInstall.subscribe, modelInstall.getState, modelInstall.getState);
}
