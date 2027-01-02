/**
 * Talking with Neo without hands, as the page sees it. What happens when is decided in
 * `conversation.js`; this opens the microphone, keeps it open, and closes it.
 *
 * It takes the microphone over from a dictation that is running, so what was said before
 * somebody pressed "Hands-free" counts too. A yes to a question of Neo's is never taken by
 * voice: a room has more than one person in it.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { api } from "../api.js";
import { goOnReading, isReading, restReading, sounds, stopReading, wordsBeingRead } from "../readAloud.js";
import { createConversation } from "./conversation.js";
import { createMeter } from "./meter.js";
import { captureSupport, startRecording } from "./recorder.js";

const reader = {
  reading: isReading, sounds, words: wordsBeingRead, hold: restReading, goOn: goOnReading, stop: stopReading,
};

const engine = { free: Promise.resolve() }; // the one of every talk, see `conversation.js`

async function wordsOf(pcm) {
  let text = "";
  let failure = "";
  await api.transcribeVoice(pcm, {
    onEvent: (event) => {
      if (event.type === "final") text = event.text ?? "";
      else if (event.type === "error") failure = event.detail || "That could not be written down.";
    },
  });
  if (failure) throw new Error(failure);
  return text;
}

export function useTalk({ dictation, working, asking, onSay, onStop, onYes }) {
  //: "" while it is off, else "opening", "waiting" (for a click the browser wants), "listening",
  //: "hearing" or "understanding".
  const [phase, setPhase] = useState("");
  const [error, setError] = useState(null);
  const [meter] = useState(createMeter);
  const run = useRef(null);
  const now = useRef({});
  now.current = { dictation, working, asking, onSay, onStop, onYes };

  const end = useCallback((why = null) => {
    const mine = run.current;
    if (!mine) return;
    run.current = null;
    if (mine.conversation) {
      mine.conversation.end();
      reader.stop();
    }
    mine.session?.stop().catch(() => {});
    meter.reset();
    setPhase("");
    if (why?.message) setError(why);
  }, [meter]);

  const begin = useCallback(async () => {
    if (run.current) return;
    setError(null);
    const support = captureSupport();
    if (!support.supported) {
      setError({ message: support.message, remedy: support.remedy });
      return;
    }
    const mine = run.current = {};
    setPhase("opening");
    api.warmVoice().catch(() => { /* it is loaded with the first words instead */ });
    try {
      mine.session = now.current.dictation.handOver() ?? await startRecording({
        onWaiting: () => { if (run.current === mine) setPhase("waiting"); },
      });
    } catch (caught) {
      if (run.current === mine) end({ message: caught?.message ?? "The microphone could not be started.", remedy: caught?.remedy });
      return;
    }
    if (run.current !== mine) { // ended while the browser was asking
      mine.session.stop().catch(() => {});
      return;
    }
    mine.conversation = createConversation({
      microphone: mine.session,
      transcribe: wordsOf,
      engine,
      reader,
      asking: () => Boolean(now.current.asking),
      onSay: (text) => { if (run.current === mine) now.current.onSay(text); },
      onStop: () => { if (now.current.working) now.current.onStop(); },
      onYes: () => now.current.onYes(),
      onError: (caught) => end({ message: caught?.message || "That could not be written down." }),
      onChange: setPhase,
    });
    mine.session.follow({
      onLevel: ({ rms }) => {
        if (run.current !== mine) return;
        meter.set({ level: rms, seconds: mine.session.seconds });
        mine.conversation.hear(rms);
      },
      onError: (caught) => {
        if (run.current === mine && caught?.code === "track_ended") end({ message: "The microphone was disconnected." });
      },
    });
    setPhase("listening");
  }, [end, meter]);

  useEffect(() => () => end(), [end]);

  const stop = useCallback(() => end(), [end]);
  const dismissError = useCallback(() => setError(null), []);
  return useMemo(() => ({
    on: Boolean(phase), phase, error, meter, begin, end: stop, dismissError,
  }), [phase, error, meter, begin, stop, dismissError]);
}
