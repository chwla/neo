import { useEffect, useRef } from "react";

import Icon from "./WorkspaceIcon.jsx";

const seen = (element) => Boolean(element?.offsetParent);

/** On a phone what is open takes the whole page, and this leads back to its list. Beside a list
 *  that can be seen it is not there (workspace.css). */
export default function BackToList({ to, onBack }) {
  const button = useRef(null);
  useEffect(() => {
    if (!seen(button.current)) return;
    button.current.closest(".ws").scrollTop = 0;
    // The row that was pressed is gone with the list, and the keyboard would start over.
    if (!seen(document.activeElement)) button.current.focus();
  }, []);
  function back() {
    const row = button.current.closest(".ws").querySelector(".ws-row.active");
    onBack();
    requestAnimationFrame(() => {
      if (!seen(row)) return; // they stayed after all
      row.scrollIntoView({ block: "center" });
      row.focus({ preventScroll: true });
    });
  }
  return (
    <button ref={button} type="button" className="ws-back" onClick={back}>
      <Icon name="back" />
      {to}
    </button>
  );
}
