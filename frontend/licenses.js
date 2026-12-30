import { existsSync, readFileSync, readdirSync } from "node:fs";
import { dirname, join, sep } from "node:path";
import { fileURLToPath } from "node:url";

const FONTS = join(dirname(fileURLToPath(import.meta.url)), "src", "fonts");

/** The folder of the package a bundled file came from, or null for Neo's own files. */
export function packageFolder(id) {
  const parts = id.replace(/^\0/, "").split("?")[0].split(/[\\/]/);
  const at = parts.lastIndexOf("node_modules");
  if (at < 0) return null;
  return parts.slice(0, at + (parts[at + 1]?.startsWith("@") ? 3 : 2)).join(sep);
}

/** Name, version, licence and its text for each package folder, sorted by name. */
export function notices(folders) {
  return [...new Set(folders)].map((folder) => {
    const about = JSON.parse(readFileSync(join(folder, "package.json"), "utf8"));
    const file = readdirSync(folder).find((name) => /^licen[cs]e/i.test(name));
    // A package that ships no text cannot be passed on properly: the build says so.
    if (!file) throw new Error(`${about.name} has no licence file`);
    const text = readFileSync(join(folder, file), "utf8").replace(/\r\n/g, "\n").trim();
    return { title: `${about.name} ${about.version} (${about.license})`, text };
  }).sort((a, b) => a.title.localeCompare(b.title, "en"));
}

/** Writes assets/licenses.txt, which Neo serves: their licences ask that the notice travels along. */
export default function licenses() {
  return {
    name: "neo-licenses",
    apply: "build",
    generateBundle(_, bundle) {
      const used = Object.values(bundle).flatMap((chunk) => Object.keys(chunk.modules ?? {}));
      const parts = notices(used.map(packageFolder).filter(Boolean));
      const fonts = existsSync(FONTS) ? readdirSync(FONTS).filter((name) => name.startsWith("OFL-")).sort() : [];
      for (const name of fonts) {
        parts.push({ title: name.replace(/^OFL-|\.txt$/g, "").replace(/-/g, " ") + " (OFL-1.1)",
          text: readFileSync(join(FONTS, name), "utf8").trim() });
      }
      this.emitFile({
        type: "asset", fileName: "assets/licenses.txt",
        source: "Software and typefaces in Neo's interface, each under its own licence.\n\n"
          + parts.map(({ title, text }) => `${"=".repeat(78)}\n${title}\n${"=".repeat(78)}\n\n${text}\n`).join("\n"),
      });
    },
  };
}
