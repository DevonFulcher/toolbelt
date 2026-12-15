// The action cell of a Self finding: Act on this starts the act agent on the
// finding's recommendation. The server holds the state (the run is kept on the
// finding), so a reload shows a run in progress; the outcome arrives with the
// live self-review. Acting again is offered only when the last run failed,
// timed out or was stopped.
import { useEffect, useState } from "react";
import { actOnFinding } from "../api/client";
import type { SelfFinding } from "../api/generated";
import { ChatLink } from "./AgentsView";
import { Markdown } from "./runChat/Markdown";

const STATE_LABEL: Record<string, string> = {
  running: "Running",
  succeeded: "Acted",
  failed: "Failed",
  timed_out: "Timed out",
  stopped: "Stopped",
  cap_reached: "Hit its cap",
  abandoned: "Abandoned",
  deciding: "Waiting for you",
};

export function ActOnFinding({ finding }: { finding: SelfFinding }) {
  const act = finding.act;
  // True from the click until the finding shows the run it started.
  const [requested, setRequested] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => setRequested(false), [act?.run_id]);

  const start = (): void => {
    setRequested(true);
    setProblem(null);
    actOnFinding(finding.id).catch((failure: unknown) => {
      setRequested(false);
      setProblem(failure instanceof Error ? failure.message : String(failure));
    });
  };

  const working = act?.state === "running";
  const canStart = act === null || act.can_retry;
  return (
    <div className="self-act">
      {act !== null && (
        <div className="self-act-run">
          <strong>{STATE_LABEL[act.state] ?? act.state}</strong>{" "}
          <ChatLink runId={act.run_id} />
          {act.state !== "running" && act.summary && <Markdown text={act.summary} />}
          {act.state !== "succeeded" && act.error && (
            <p className="self-problem">{act.error}</p>
          )}
        </div>
      )}
      {(canStart || working) && (
        <button type="button" disabled={requested || working} onClick={start}>
          {requested ? "Starting…" : working ? "Acting…" : act === null ? "Act on this" : "Act again"}
        </button>
      )}
      {problem && <p className="self-problem">{problem}</p>}
    </div>
  );
}
