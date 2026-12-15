// How far a branch is behind its base branch, and a way to bring it up to date
// (`toolbelt git sync --merge-base-branch`: merges origin/<base> into the top
// of the branch's stack and pushes). Nothing shows when it is not behind. The
// click starts the sync on the server in the background; the button reads
// "Syncing…" until the card's state says it ended, and why it failed is shown
// on the card, with the button to try again.
import { useEffect, useState } from "react";
import { syncWithBase } from "../api/client";
import type { BehindBaseInfo } from "../api/generated";
import { PillButton } from "./presentation";

export function BehindBaseControls({ id, info }: { id: string; info: BehindBaseInfo }) {
  // The request was accepted and the card's own state has not yet shown the end
  // of the sync (it read in progress and no longer does, or a new reason, or the
  // count moving).
  const [accepted, setAccepted] = useState<{ notice: string | null; behind: number; sawSyncing: boolean } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);

  useEffect(() => {
    if (!accepted) return;
    if (info.syncing) {
      if (!accepted.sawSyncing) setAccepted({ ...accepted, sawSyncing: true });
    } else if (accepted.sawSyncing || info.notice !== accepted.notice || info.behind !== accepted.behind) {
      setAccepted(null);
    }
  }, [info, accepted]);

  const working = accepted !== null || info.syncing;
  if (info.behind === 0 && !working && info.notice === null) return null;

  const start = (): void => {
    setProblem(null);
    setAccepted({ notice: info.notice, behind: info.behind, sawSyncing: false });
    syncWithBase(id).catch((error: unknown) => {
      setProblem(error instanceof Error ? error.message : String(error));
      setAccepted(null);
    });
  };

  const shown = problem ?? (working ? null : info.notice);
  return (
    <>
      <PillButton
        className="behind-base"
        tone="amber"
        disabled={working}
        title={`Merge ${info.base} into this stack and push`}
        onClick={start}
      >
        {working ? "Syncing…" : `commits behind ${info.base}: ${info.behind}`}
      </PillButton>
      {shown !== null && (
        <div className="error behind-base-error" role="alert">
          {shown}
        </div>
      )}
    </>
  );
}
