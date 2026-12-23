import { useCallback, useEffect, useRef, useState } from "react";

import { api } from "./api.js";

const RETRY_MS = 10000;

/**
 * What the app itself needs to know about Neo's built-in AI.
 *
 * `null` until the server has said whether it is switched on. Its code (localAi.js and the
 * screens) is only downloaded when it is. The store changes with every download tick; this
 * changes only when something the app shows would.
 *
 * Switched off, chat depends on another program. `why` then says what is missing, so somebody
 * new learns it before their first message fails. It is asked again when they come back to
 * this window, which is where starting or installing that program takes them away from.
 */
export function useLocalAi(onModel) {
  const [summary, setSummary] = useState(null);
  const store = useRef(null);
  const modelChanged = useRef(onModel);
  useEffect(() => { modelChanged.current = onModel; }, [onModel]);
  const lookAgain = useRef(null);

  useEffect(() => {
    let alive = true;
    let timer = null;
    const stops = [];

    async function begin() {
      try {
        const status = await api.localAi();
        if (!alive) return;
        if (!status.enabled) {
          setSummary({ enabled: false });
          let missing = "";
          const look = async () => {
            const { features } = await api.llmFeatures().catch(() => ({ features: null }));
            const chat = features?.find((row) => row.feature === "chat");
            const why = chat?.state === "unavailable" && chat.on_this_computer ? chat.why : "";
            if (!alive || !chat || why === missing) return;
            missing = why;
            setSummary({ enabled: false, why });
          };
          const back = () => { if (missing && document.visibilityState === "visible") look(); };
          window.addEventListener("focus", back);
          document.addEventListener("visibilitychange", back);
          stops.push(() => {
            window.removeEventListener("focus", back);
            document.removeEventListener("visibilitychange", back);
          });
          lookAgain.current = look;
          await look();
          return;
        }
        const { localAi, summaryOf } = await import("./localAi.js");
        if (!alive) return;
        let shown = "";
        const show = () => {
          const { status: known, ...rest } = localAi.get();
          if (!known) return;
          const next = summaryOf({ status: known, ...rest });
          if (JSON.stringify(next) === shown) return;
          shown = JSON.stringify(next);
          setSummary(next);
        };
        store.current = localAi;
        localAi.accept(status);
        stops.push(localAi.subscribe(show), localAi.onModel(() => modelChanged.current()), localAi.reset);
        show();
      } catch (error) {
        if (!alive) return;
        // An answer, even a refusal, is final. No answer is not.
        if (error.status) setSummary({ enabled: false });
        else timer = setTimeout(begin, RETRY_MS);
      }
    }

    begin();
    return () => {
      alive = false;
      clearTimeout(timer);
      store.current = null;
      lookAgain.current = null;
      for (const stop of stops) stop();
    };
  }, []);

  const refresh = useCallback(() => { store.current?.refresh(); lookAgain.current?.(); }, []);
  return [summary, refresh];
}
