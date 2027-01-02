/** What a printed answer, or the PDF made of it, is called: its first words. */
export function nameOf(text) {
  const first = String(text || "").split("\n").map((line) => line.replace(/[*_`#>|]/g, " ").replace(/\s+/g, " ").trim()).find(Boolean);
  return first ? first.slice(0, 60).trim() : "Answer";
}

/**
 * Prints one answer and nothing else. Every browser can save what it prints as a PDF, and the
 * page's title is the name it offers. ``html`` is what the answer is shown with.
 */
export function printAnswer(html, text) {
  document.querySelector(".print-only")?.remove();
  const page = document.createElement("div");
  page.className = "print-only chat-content";
  page.innerHTML = html;
  page.querySelectorAll(".code-copy").forEach((button) => button.remove());
  const title = document.title;
  document.title = nameOf(text);
  document.body.append(page);
  document.documentElement.classList.add("is-printing");
  window.addEventListener("afterprint", () => {
    page.remove();
    document.documentElement.classList.remove("is-printing");
    document.title = title;
  }, { once: true });
  window.print();
}
