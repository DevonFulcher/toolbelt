// A branch's autonomous-agent runs in a dialog: the runs on the left, newest
// first, and what the selected one cost and did, with its conversation, on the
// right. Opened by the Runs button of a card.
import { useState } from "react";
import type { AgentRunInfo } from "../api/generated";
import {
  ChatLink,
  RUN_TEXT,
  RUN_TONE,
  jobsLabel,
  runCost,
  when,
} from "./AgentsView";
import { Dialog } from "./Dialog";
import { Pill } from "./presentation";
import { Markdown } from "./runChat/Markdown";
import { RunTranscript } from "./runChat/RunTranscript";

export function RunsDialog({
  branch,
  runs,
  initialRunId = null,
  onClose,
}: {
  branch: string;
  runs: AgentRunInfo[];
  /** The run shown first (default: the latest). */
  initialRunId?: string | null;
  onClose: () => void;
}) {
  const [selected, setSelected] = useState<string | null>(initialRunId);
  // The latest run until another is picked; the list is pushed, so a picked run that
  // is no longer listed falls back to the latest too.
  const run =
    runs.find((candidate) => candidate.run_id === selected) ?? runs[0];

  return (
    <Dialog title={`Agent runs: ${branch}`} onClose={onClose}>
      <div className="runs">
        <ul className="runs-list" aria-label="Runs">
          {runs.map((candidate) => (
            <li key={candidate.run_id}>
              <button
                type="button"
                className="run-item"
                aria-current={candidate.run_id === run.run_id}
                onClick={() => setSelected(candidate.run_id)}
              >
                <span className="run-item-what">
                  <Pill tone={RUN_TONE[candidate.state]}>
                    {RUN_TEXT[candidate.state]}
                  </Pill>
                  {` ${jobsLabel(candidate.trigger, candidate.issues)}`}
                </span>
                <span className="muted">{`${when(candidate.started_at)} · ${runCost(candidate.cost_usd)}`}</span>
              </button>
            </li>
          ))}
        </ul>
        <section className="run-detail" aria-label="Run">
          <dl className="run-facts">
            <Fact label="State">
              <Pill tone={RUN_TONE[run.state]}>{RUN_TEXT[run.state]}</Pill>
            </Fact>
            <Fact label="What it did">
              {jobsLabel(run.trigger, run.issues)}
            </Fact>
            <Fact label="Started">{when(run.started_at)}</Fact>
            <Fact label="Finished">
              {run.ended_at ? when(run.ended_at) : "not yet"}
            </Fact>
            <Fact label="Cost">{runCost(run.cost_usd)}</Fact>
            <Fact label="Turns">{String(run.turns)}</Fact>
            <Fact label="Model">{run.model}</Fact>
          </dl>
          {run.error ? (
            <p className="error">{run.error}</p>
          ) : run.summary ? (
            <div className="agent-run-summary">
              <Markdown text={run.summary} />
            </div>
          ) : null}
          <ChatLink runId={run.run_id} />
          <RunTranscript key={run.run_id} runId={run.run_id} />
        </section>
      </div>
    </Dialog>
  );
}

function Fact({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="run-fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
