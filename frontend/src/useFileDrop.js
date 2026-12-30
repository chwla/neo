import { useEffect, useRef, useState } from "react";

const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");

/** What was dropped, as files, and whether a folder was among it. */
export function droppedFiles(transfer) {
  const items = Array.from(transfer?.items || []).filter((item) => item.kind === "file");
  const folders = items.filter((item) => item.webkitGetAsEntry?.()?.isDirectory);
  const names = new Set(folders.map((item) => item.webkitGetAsEntry().name));
  return {
    files: Array.from(transfer?.files || []).filter((file) => !names.has(file.name) || file.type),
    folder: folders.length > 0,
  };
}

/**
 * Files dropped anywhere on the page, while `onDrop` is given. Returns whether some are
 * being held over it.
 *
 * A page with a place of its own for files (Gallery, Notes) handles the drop first and marks
 * it as handled. One that nobody handles would make the browser leave Neo and open the file,
 * so it is stopped here in any case.
 */
export function useFileDrop(onDrop) {
  const [over, setOver] = useState(false);
  const handler = useRef(onDrop);
  handler.current = onDrop;

  useEffect(() => {
    let timer = 0;
    // A drag that leaves the window sends no reliable end; one that is there keeps talking.
    const holding = () => {
      setOver(Boolean(handler.current));
      clearTimeout(timer);
      timer = setTimeout(() => setOver(false), 250);
    };
    const drag = (event) => {
      if (!hasFiles(event) || event.defaultPrevented) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = handler.current ? "copy" : "none";
      holding();
    };
    const drop = (event) => {
      if (!hasFiles(event) || event.defaultPrevented) return;
      event.preventDefault();
      clearTimeout(timer);
      setOver(false);
      handler.current?.(droppedFiles(event.dataTransfer));
    };
    window.addEventListener("dragover", drag);
    window.addEventListener("drop", drop);
    return () => {
      clearTimeout(timer);
      window.removeEventListener("dragover", drag);
      window.removeEventListener("drop", drop);
    };
  }, []);

  return over && Boolean(onDrop);
}
