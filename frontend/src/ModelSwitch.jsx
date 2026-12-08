/**
 * Choosing another chat model, from the message box.
 *
 * Asks first only when something would get worse, or when what people write would go to a
 * service they have not agreed to yet. Otherwise it switches, and one line says what moved.
 */

import { useEffect, useState } from "react";

import { api } from "./api.js";
import { SwitchDialog, asksFirst, movedText } from "./localAiParts.jsx";

export default function ModelSwitch({ entry, name, onDone, onClose }) {
  const [question, setQuestion] = useState(null);
  const [busy, setBusy] = useState(false);

  async function choose(told) {
    setBusy(true);
    try {
      const config = await api.selectLlm(entry.id, told);
      onDone(entry.id, config, movedText(name, config));
    } catch (error) {
      onClose(entry.id, error.message);
    }
  }

  useEffect(() => {
    let alive = true;
    api.llmEffects(entry.id).then(
      (found) => {
        if (!alive) return;
        if (asksFirst(found)) setQuestion(found);
        else choose(false);
      },
      (error) => alive && onClose(entry.id, error.message),
    );
    return () => { alive = false; };
    // Keyed by the entry: another choice is another mount.
  }, []);

  if (!question) return null;
  return (
    <SwitchDialog name={name} {...question} busy={busy} onClose={() => onClose(entry.id)}
      onConfirm={() => choose(Boolean(question.ask))} />
  );
}
