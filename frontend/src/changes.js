/** A run's changes, read from its unified diff. */

/** `[{ path, status, added, removed, lines }]`, or [] for a text that is no diff. */
export function readChanges(patch) {
  const files = [];
  let file = null, left = 0, right = 0;
  let before = 0, after = 0;  // lines of the hunk still to come, so "--- x" in a file is no header
  const begin = () => {
    file = { path: "", status: "changed", added: 0, removed: 0, lines: [] };
    files.push(file);
  };
  for (const line of String(patch || "").replace(/\n$/, "").split("\n")) {
    const hunk = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line);
    if (before > 0 || after > 0) {
      if (line.startsWith("+")) {
        after -= 1;
        file.added += 1;
        file.lines.push({ kind: "added", number: right++, text: line.slice(1) });
      } else if (line.startsWith("-")) {
        before -= 1;
        file.removed += 1;
        file.lines.push({ kind: "removed", number: left++, text: line.slice(1) });
      } else if (!line.startsWith("\\")) {
        [before, after, left] = [before - 1, after - 1, left + 1];
        file.lines.push({ kind: "same", number: right++, text: line.slice(1) });
      }
    } else if (line.startsWith("diff --git ")) {
      begin();
      file.path = / b\/(.*)$/.exec(line)?.[1] || "";
    } else if (hunk && file) {
      if (file.lines.length) file.lines.push({ kind: "gap" });
      if (hunk[1] === "0" && hunk[2] === "0") file.status = "new";
      if (hunk[3] === "0" && hunk[4] === "0") file.status = "deleted";
      [left, right] = [Number(hunk[1]), Number(hunk[3])];
      [before, after] = [Number(hunk[2] ?? 1), Number(hunk[4] ?? 1)];
    } else if (line.startsWith("--- ")) {
      if (!file || file.lines.length) begin();
      if (line === "--- /dev/null") file.status = "new";
    } else if (line.startsWith("+++ ") && file) {
      if (line === "+++ /dev/null") file.status = "deleted";
      else file.path = line.slice(4).replace(/^b\//, "").replace(/\t.*$/, "");
    }
  }
  return files.filter((one) => one.path && one.lines.length);
}

/**
 * Where kept comments stand now. The changes may be others by now, so each is looked for by its
 * line: `at` has those that still have one, by file and place, `off` the keys of the rest.
 */
export function placed(files, comments) {
  const at = {}, off = [], moved = [];
  const linesOf = (path) => files.find((file) => file.path === path)?.lines || [];
  const same = (line, said) => line?.kind === said.line.kind && line.text === said.line.text;
  // Those that still stand where they stood come first, or a moved one takes their place.
  for (const [key, said] of Object.entries(comments)) {
    const before = Number(key.slice(key.lastIndexOf("\n") + 1));
    const line = linesOf(said.path)[before];
    if (same(line, said) && line.number === said.line.number) at[`${said.path}\n${before}`] = { ...said, line };
    else moved.push([key, said]);
  }
  for (const [key, said] of moved) {
    const lines = linesOf(said.path);
    const found = lines.flatMap((line, index) => (same(line, said) && !at[`${said.path}\n${index}`] ? [index] : []));
    // In two places it could mean either.
    if (found.length === 1) at[`${said.path}\n${found[0]}`] = { ...said, line: lines[found[0]] };
    else off.push(key);
  }
  return { at, off };
}

/** The comments as one message: each with the file, the line and what stands there. */
export function writeComments(comments) {
  const parts = comments.map(({ path, line, text }) => {
    const code = line.text.trim();
    const where = `${path}, ${line.kind === "removed" ? `line ${line.number} before your change (you removed it)` : `line ${line.number}`}:`;
    const fence = code.includes("```") ? "~~~~" : "```";
    return [where, ...(code ? [`${fence}\n${line.text}\n${fence}`] : []), text.trim()].join("\n");
  });
  return `About your changes:\n\n${parts.join("\n\n")}`;
}
