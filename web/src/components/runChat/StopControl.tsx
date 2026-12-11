// The Stop button of a working run: it reads "Stopping…" at once, and a refusal is shown beside it.
import { useState } from "react";
import { stopAgentRun } from "../../api/client";

export function StopControl({ runId }: { runId: string }) {
  const [state, setState] = useState<{ stopping: boolean; error: string | null }>({ stopping: false, error: null });
  return (
    <>
      <button
        type="button"
        className="chat-stop"
        disabled={state.stopping}
        onClick={() => {
          setState({ stopping: true, error: null });
          stopAgentRun(runId).catch((failure: unknown) =>
            setState({ stopping: false, error: failure instanceof Error ? failure.message : String(failure) }),
          );
        }}
      >
        {state.stopping ? "Stopping…" : "Stop"}
      </button>
      {state.error && <span className="error" role="alert">{`Could not stop: ${state.error}`}</span>}
    </>
  );
}
