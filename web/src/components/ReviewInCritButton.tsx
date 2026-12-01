// "Review in crit" on a card: opens the branch's changes against its parent in crit. It is always there; when the
// server cannot (the branch has no parent, crit is not installed) it says why under the button.

import { useState } from "react";
import { reviewInCrit } from "../api/client";

export function ReviewInCritButton({ id, name }: { id: string; name: string }) {
  const [opening, setOpening] = useState(false);
  const [error, setError] = useState<string | null>(null);
  return (
    <>
      <button
        type="button"
        className="agents-toggle"
        disabled={opening}
        title={`Open what ${name} changes against its parent in crit`}
        onClick={() => {
          setOpening(true);
          setError(null);
          reviewInCrit(id)
            .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : String(reason)))
            .finally(() => setOpening(false));
        }}
      >
        {opening ? "Opening crit…" : "Review in crit"}
      </button>
      {error !== null && (
        <div className="error" role="alert">
          {error}
        </div>
      )}
    </>
  );
}
