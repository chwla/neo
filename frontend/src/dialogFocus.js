import { useEffect, useRef, useState } from "react";

// Where the keyboard is while a dialog is open: in it, and afterwards back where it was.

const REACHABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), '
  + 'select:not([disabled]), textarea:not([disabled]), summary, [contenteditable="true"], [tabindex="0"]';

const open = [];

/** Where Tab goes from `at` in `list`, or null if the browser gets it right by itself. */
export function nextInside(list, at, back) {
  if (!list.length) return null;
  const now = list.indexOf(at);
  if (now < 0) return back ? list.at(-1) : list[0];
  if (back && now === 0) return list.at(-1);
  return !back && now === list.length - 1 ? list[0] : null;
}

/** The one after `at` in `list`, or before it, round and round. */
export function beside(list, at, back) {
  const now = list.indexOf(at);
  if (now < 0) return (back ? list.at(-1) : list[0]) ?? null;
  return list.at((now + (back ? -1 : 1)) % list.length);
}

export function useDialogFocus() {
  const ref = useRef(null);
  // Read while it is being drawn: afterwards a field of the dialog may have the focus already.
  const [before] = useState(() => (typeof document === "undefined" ? null : document.activeElement));

  useEffect(() => {
    const dialog = ref.current;
    if (!dialog) return undefined;
    open.push(dialog);
    if (!dialog.contains(document.activeElement)) dialog.focus({ preventScroll: true });

    let instead = null;
    function onKeyDown(event) {
      if (event.key !== "Tab" || event.defaultPrevented || open.at(-1) !== dialog) return;
      const list = [...dialog.querySelectorAll(REACHABLE)].filter((one) => one.tabIndex >= 0 && one.getClientRects().length);
      const next = event.target === dialog && !event.shiftKey ? null : nextInside(list, document.activeElement, event.shiftKey);
      if (next) {
        event.preventDefault();
        next.focus();
        return;
      }
      instead = beside(list, document.activeElement, event.shiftKey);
      setTimeout(() => { instead = null; });
    }
    // Safari passes over buttons, and so goes from a field in the middle straight out of the dialog.
    function onFocusIn(event) {
      if (!instead || open.at(-1) !== dialog || dialog.contains(event.target)) return;
      const next = instead;
      instead = null;
      next.focus();
    }
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("focusin", onFocusIn);
    return () => {
      document.removeEventListener("keydown", onKeyDown);
      document.removeEventListener("focusin", onFocusIn);
      open.splice(open.indexOf(dialog), 1);
      const now = document.activeElement;
      // Not if the person, or what closed the dialog, has put it somewhere else since.
      if (before?.isConnected && (!now || now === document.body || dialog.contains(now))) before.focus({ preventScroll: true });
    };
  }, [before]);

  return ref;
}
