import { useEffect, useState } from "react";

import { api } from "./api.js";
import { placed } from "./localAi.js";

/** One line, only while a feature cannot work or works less well with its model. */
export default function FeatureNotice({ feature, model = "", className = "", onOpen }) {
  const [row, setRow] = useState(null);
  useEffect(() => {
    let alive = true;
    api.llmFeatures().then(
      ({ features }) => alive && setRow(features.find((each) => each.feature === feature)),
      () => {},
    );
    return () => { alive = false; };
  }, [feature, model]);
  if (!row || row.state === "ready") return null;
  return (
    <div className={`composer-usage-warning ${className}`}>
      <span>
        <span>{placed(row.why)}</span>
        {onOpen ? <button type="button" className="composer-notice-action" onClick={onOpen}>See why</button> : null}
      </span>
    </div>
  );
}
