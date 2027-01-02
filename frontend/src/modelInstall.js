/** The model on its way from Ollama. Neo downloads it; any page can look, leave and come back. */
import { useSyncExternalStore } from "react";

import { api } from "./api.js";

const STATUS = { done: "done", error: "failed", cancelled: "cancelled", needs_engine: "needs_engine", manual_only: "failed" };

/** One event of the download as the page keeps it. */
export function installState(id, event) {
  return {
    id,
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

  async function follow(id) {
    const mine = new AbortController();
    reading = mine;
    try {
      await calls.installLocalModel(id, (event) => { if (reading === mine) tell(installState(id, event)); }, mine.signal);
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
      return follow(id);
    },
    /** After a reload: join what is under way, or hear how it ended. */
    async resume() {
      if (reading || state) return;
      const found = await calls.localModelInstall().catch(() => null);
      if (!found?.model_id || reading || state) return;
      tell(installState(found.model_id, found.event));
      if (found.running) await follow(found.model_id);
      else if (state.status === "done") for (const call of ready) call();
    },
    cancel() {
      if (!state || state.status !== "working") return;
      const { id } = state;
      calls.cancelLocalModelInstall(id).catch(() => {});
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
