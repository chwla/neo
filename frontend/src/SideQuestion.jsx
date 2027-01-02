import { useEffect, useRef, useState } from "react";

import { api } from "./api.js";
import { renderMessageHtml } from "./chatPresentation.js";
import { copyText } from "./clipboard.js";
import { registerModal } from "./modalStack.js";

/**
 * A question on the side: a small window over the message box, for something that should not
 * wait for the answer being written and does not belong in the chat. What is said in it is
 * gone when it closes. `from` is what the message box sent here, { first }, new each time.
 */
export default function SideQuestion({ chatId, from, mayWait = false, onClose }) {
  const [said, setSaid] = useState([]);
  const [text, setText] = useState("");
  const [asking, setAsking] = useState(false);
  const field = useRef(null);
  const list = useRef(null);
  const running = useRef(null);
  const taken = useRef(null);

  async function ask(question) {
    const earlier = said.filter((one) => one.answer && !one.error)
      .slice(-6).map(({ question: before, answer }) => ({ question: before, answer }));
    const at = said.length;
    const change = (part) => setSaid((all) => all.map((one, i) => (i === at ? { ...one, ...part(one) } : one)));
    const control = new AbortController();
    running.current = control;
    setSaid((all) => [...all, { question, answer: "" }]);
    setAsking(true);
    try {
      await api.askAside(chatId, {
        question, earlier, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
      }, (event) => {
        if (event.type === "chunk") change((one) => ({ answer: one.answer + event.content }));
        else if (event.type === "done") change(() => ({ done: true, cut: event.cut }));
      }, control.signal);
    } catch (caught) {
      change(() => ({ error: caught.message || String(caught) }));
    }
    if (!control.signal.aborted) setAsking(false);
  }

  function submit(event) {
    event.preventDefault();
    const question = text.trim();
    if (!question || asking) return;
    setText("");
    ask(question);
  }

  useEffect(() => {
    field.current?.focus();
    if (!from?.first || taken.current === from) return;
    taken.current = from;
    if (asking) setText(from.first);
    else ask(from.first);
    // eslint-disable-next-line react-hooks/exhaustive-deps -- each question is taken over once
  }, [from]);
  useEffect(() => () => { running.current?.abort(); taken.current = null; }, []);
  const closing = useRef(onClose);
  useEffect(() => { closing.current = onClose; }, [onClose]);
  useEffect(() => registerModal(() => closing.current?.()), []);
  // The last words stay in view while they come, unless the person has scrolled up to read.
  useEffect(() => {
    const box = list.current;
    if (box && box.scrollHeight - box.scrollTop - box.clientHeight < 120) box.scrollTop = box.scrollHeight;
  }, [said]);

  return (
    <section className="aside" role="dialog" aria-label="Ask on the side">
      <header>
        <strong>On the side</strong>
        <span>Not part of the chat, and gone when you close it</span>
        <button type="button" className="ahead-act" onClick={onClose} aria-label="Close" title="Close (Esc)">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 7l10 10" /><path d="M17 7 7 17" /></svg>
        </button>
      </header>
      {said.length ? (
        <div className="aside-said" ref={list} aria-live="polite">
          {said.map((one, index) => (
            // eslint-disable-next-line react/no-array-index-key -- nothing is ever taken out
            <article key={index}>
              <p className="aside-asked">{one.question}</p>
              {one.answer ? (
                <div className="chat-content" dangerouslySetInnerHTML={{ __html: renderMessageHtml(one.answer) }} />
              ) : one.error ? null : (
                <p className="aside-wait" role="status">
                  {mayWait ? "The AI on this computer may finish the other answer first" : "Thinking"}
                </p>
              )}
              {one.error ? <p className="aside-error" role="alert">{one.error}</p> : null}
              {one.cut ? <p className="aside-wait">This was cut short. Ask it in the chat for the whole answer.</p> : null}
              {one.done && one.answer ? (
                <button type="button" className="ahead-word" onClick={() => copyText(one.answer)}>Copy</button>
              ) : null}
            </article>
          ))}
        </div>
      ) : null}
      <form className="aside-ask" onSubmit={submit}>
        <input ref={field} value={text} maxLength={8000} onChange={(event) => setText(event.target.value)}
          aria-label="Your question" placeholder={said.length ? "Ask something else" : "A quick question about this chat"} />
        <button type="submit" className="ahead-word is-main" disabled={asking || !text.trim()}>Ask</button>
      </form>
    </section>
  );
}
