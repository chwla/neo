import { firstWords } from "./smallWindow.js";

// Documents that go along with a message: what their chips and the line under an answer say.

const PARTS = { Page: ["page", "pages"], Slide: ["slide", "slides"], Sheet: ["sheet", "sheets"] };

function counted(count, part) {
  const [one, many] = PARTS[part] ?? PARTS.Page;
  return `${count} ${count === 1 ? one : many}`;
}

/** What is known about an attached file: `{ text, problem }`, in few words. */
export function fileState(file, size) {
  const about = file.metadata ?? {};
  if (file.selected) return { text: `\u201c${firstWords(file.selected.text)}\u201d` };
  if (about.reading === "waiting") {
    const { done = 0, total = 0 } = file.progress ?? {};
    return { text: total > 1 ? `Reading page ${Math.min(done + 1, total)} of ${total}` : "Reading", busy: true };
  }
  if (about.problem) return { text: about.problem, problem: true };
  if (about.preview_supported === false) return { text: "Neo cannot read this kind of file.", problem: true };
  if (about.pages_not_read) return { text: `${counted(about.pages_not_read, about.part)} could not be read`, problem: true };
  if (about.truncated) return { text: "Too long, so Neo has only its first part", problem: true };
  if (about.pages > 1) return { text: counted(about.pages, about.part) };
  return { text: size };
}

/** What a message on its way shows of its files. The server stores the same with it. */
export function sentFiles(files) {
  return files.map((file) => ({ id: file.id, name: file.display_name }));
}

/** Where the chip under a message leads: to the file, or to the web page Neo opened. */
export function fileLink(file, download) {
  if (!/^https?:\/\//i.test(file.url ?? "")) return { href: download(file.id), title: `Open ${file.name}` };
  return { href: file.url, title: file.url, target: "_blank", rel: "noreferrer" };
}

/** Which links of the message could not be opened. A small model may leave that out. */
export function unreadLine(links) {
  return (links ?? []).map(({ url, why }) => `Could not open ${url.replace(/^https?:\/\/(www\.)?/i, "").split("/")[0]}. ${why}`).join(" ");
}

/** Which documents an answer comes from, and how much of them Neo looked at. */
export function documentsLine(used) {
  return (used ?? []).map(({ name, pages, part, seen, sheets, whole, notes }) => {
    if (whole) return notes ? `Read all of ${name}` : `Read ${name}`;
    if (sheets?.length) return `Looked at ${sheets.map((sheet) => sheet.replace(/^Sheet /, "")).join(", ")} in ${name}`;
    if (!seen) return `Looked at parts of ${name}`;
    const [one, many] = PARTS[part] ?? PARTS.Page;
    return `Looked at ${/^\d+$/.test(seen) ? one : many} ${seen}${pages ? ` of ${pages}` : ""} in ${name}`;
  }).join(" · ");
}
