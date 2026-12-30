import { COPY_FAILED_MESSAGE, copyText } from "./clipboard.js";

const SAID_MS = 1600;

/**
 * The Copy button of every code block (`renderMarkdown` draws it), wherever one is shown.
 *
 * The blocks are plain HTML inside the text of an answer, a note or a report, and an answer is
 * drawn again and again while it is written, so one listener on the page serves them all.
 */
export function installCodeCopy(root = document, copy = copyText) {
  const listen = async (event) => {
    const button = event.target?.closest?.(".code-copy");
    if (!button || button.dataset.own) return;
    const code = button.closest(".code-block")?.querySelector("pre");
    if (!code) return;
    const done = await copy(code.textContent);
    button.textContent = done ? "Copied" : "Not copied";
    if (!done) button.title = COPY_FAILED_MESSAGE;
    setTimeout(() => { button.textContent = "Copy"; button.removeAttribute("title"); }, SAID_MS);
  };
  root.addEventListener("click", listen);
  return () => root.removeEventListener("click", listen);
}
