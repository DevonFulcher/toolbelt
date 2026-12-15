// The Agent group of a task card: what the autonomous agents would do or why
// none is on it, its latest run, and what the task has cost (interactive and
// autonomous).
import { useCallback, useState } from "react";
import { startAgentRun, stopAgentRun, validateTask } from "../api/client";
import type {
  AgentRunInfo,
  BranchExtras,
  CardValidation,
} from "../api/generated";
import { formatUsd } from "../logic/spendFormat";
import {
  ChatLink,
  RUN_TEXT,
  RUN_TONE,
  jobsLabel,
  reasonText,
  runCost,
  when,
} from "./AgentsView";
import { RunsDialog } from "./RunsDialog";
import { Age, Pill, PillButton } from "./presentation";

const NO_RUN = <span className="muted">–</span>;

type SlotProps = {
  id: string;
  label: string;
  state?: "ok" | "na" | "gap";
  children: React.ReactNode;
};

/** What the agent lane's pill leaves out: the latest run's trigger, and how far it has got while it runs. */
export function RunDetail({ run }: { run: AgentRunInfo }) {
  return (
    <>
      {` ${jobsLabel(run.trigger, run.issues)}`}
      {run.state === "running" && (
        <span className="muted">
          {" for "}
          <Age text="" since={run.started_at} />
          {`, turn ${run.turns}, ${runCost(run.cost_usd)} so far`}
        </span>
      )}
    </>
  );
}

/**
 * `Slot` is the card's; it is passed in so this file does not depend on Card.
 * `runState` is the card's slot of the agent lane (the latest run's state).
 */
export function AgentSlots({
  extras,
  branchId,
  Slot,
  runState,
}: {
  extras: BranchExtras | undefined;
  branchId: string;
  Slot: (props: SlotProps) => React.ReactElement;
  runState: React.ReactNode;
}) {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  /** The run the Runs dialog opens on (``null``: closed). */
  const [runsOpen, setRunsOpen] = useState<string | null>(null);
  const closeRuns = useCallback(() => setRunsOpen(null), []);
  const act = (action: () => Promise<void>): void => {
    setBusy(true);
    setProblem(null);
    // The server pushes the new state of the card when the run starts or stops.
    action()
      .catch((error: unknown) =>
        setProblem(error instanceof Error ? error.message : String(error)),
      )
      .finally(() => setBusy(false));
  };
  const agent = extras?.agent;
  const run = agent?.latest_run ?? null;
  const working = agent?.reason?.code === "working" || run?.state === "running";
  // A run asked for by hand is on its way: the server is making the decision.
  const starting = !working && (agent?.starting ?? false);

  return (
    <>
      <Slot
        id="agent_status"
        label="Autonomous agent"
        state={agent ? "ok" : "na"}
      >
        {agent === undefined ? (
          "loading agent info…"
        ) : working ? (
          <>
            <Pill tone="purple">working</Pill>{" "}
            {run && (
              <PillButton
                disabled={busy}
                onClick={() => act(() => stopAgentRun(run.run_id))}
              >
                Stop
              </PillButton>
            )}
          </>
        ) : starting ? (
          <>
            <Pill tone="purple">starting…</Pill>{" "}
            <span className="muted">
              claiming the task and starting an agent
            </span>
          </>
        ) : agent.fetch_failure ? (
          <span className="error">
            {`Can't check GitHub: ${agent.fetch_failure.error}, retrying ${agent.fetch_failure.retry_at ? `at ${when(agent.fetch_failure.retry_at)}` : "shortly"}`}
          </span>
        ) : !agent.has_action ? (
          <span className="muted">nothing for an agent to do</span>
        ) : agent.reason === null ? (
          <>
            <span className="agent-ready">{`may ${jobsLabel(agent.trigger ?? "fix_ci", agent.issues).toLowerCase()} now`}</span>
            <SavedLookupNote seconds={agent.from_saved_lookup_seconds} />{" "}
            <PillButton
              disabled={busy}
              onClick={() => act(() => startAgentRun(branchId))}
            >
              {busy ? "Starting…" : "Run an agent now"}
            </PillButton>
          </>
        ) : (
          <>
            <span className="agent-blocked">{`${jobsLabel(agent.trigger ?? "fix_ci", agent.issues)}: ${reasonText(agent.reason)}`}</span>
            <SavedLookupNote seconds={agent.from_saved_lookup_seconds} />{" "}
            {agent.can_override && (
              <PillButton
                disabled={busy}
                onClick={() => act(() => startAgentRun(branchId))}
              >
                {busy ? "Starting…" : "Run an agent anyway"}
              </PillButton>
            )}
          </>
        )}
        {agent?.validation.can_validate && !working && !starting && (
          <>
            {" "}
            <PillButton
              disabled={busy}
              title="An agent reviews this branch against its parent, before any PR exists"
              onClick={() => act(() => validateTask(branchId))}
            >
              {busy
                ? "Starting…"
                : agent.validation.validated
                  ? "Validate again"
                  : "Validate"}
            </PillButton>
          </>
        )}
        {agent && <ValidationNote validation={agent.validation} />}
        {(problem ?? agent?.start_error) && (
          <span className="error">{` ${problem ?? agent?.start_error}`}</span>
        )}
      </Slot>
      <Slot
        id="agent_runs"
        label="Number of Autonomous Runs"
        state={agent && agent.runs > 0 ? "ok" : "na"}
      >
        {agent === undefined ? "loading agent info…" : agent.runs}
      </Slot>
      {runState}
      <Slot
        id="agent_latest_runs"
        label="Latest runs"
        state={run ? "ok" : "na"}
      >
        {run ? (
          <>
            <ul className="runs-list card-runs" aria-label="Latest runs">
              {(agent?.recent_runs ?? [run]).map((candidate) => (
                <li key={candidate.run_id}>
                  <button
                    type="button"
                    className="run-item"
                    aria-haspopup="dialog"
                    onClick={() => setRunsOpen(candidate.run_id)}
                  >
                    <span className="run-item-what">
                      <Pill tone={RUN_TONE[candidate.state]}>
                        {RUN_TEXT[candidate.state]}
                      </Pill>
                      {` ${jobsLabel(candidate.trigger, candidate.issues)}`}
                    </span>
                    <span className="muted">{`${when(candidate.started_at)} · ${runCost(candidate.cost_usd)}`}</span>
                    {candidate.state === "running" && (
                      <span className="muted">
                        {candidate.activity
                          ? `Now: ${candidate.activity}`
                          : "starting up…"}
                      </span>
                    )}
                  </button>
                </li>
              ))}
            </ul>
            <span
              className={`pill tone-${RUN_TONE[run.state]}`}
              title="The state of the latest run of this branch's chat"
            >
              {run.state === "running"
                ? "working"
                : run.state === "succeeded"
                  ? "idle"
                  : RUN_TEXT[run.state]}
            </span>{" "}
            <ChatLink runId={run.run_id}>Open chat</ChatLink>
            {run.work_item_id && (
              <span className="muted">{` on task ${run.work_item_id}`}</span>
            )}
            {runsOpen !== null && agent && (
              <RunsDialog
                branch={run.branch}
                runs={agent.recent_runs}
                initialRunId={runsOpen}
                onClose={closeRuns}
              />
            )}
          </>
        ) : (
          NO_RUN
        )}
      </Slot>
    </>
  );
}

/** Where the task stands on validate, personal review and publish. */
function ValidationNote({ validation }: { validation: CardValidation }) {
  const { validated, result, opening_pr: opening, notice } = validation;
  return (
    <>
      {opening && (
        <>
          {" "}
          <Pill tone="purple">Opening PR…</Pill>
        </>
      )}
      {notice && <span className="error">{` ${notice}`}</span>}
      {validated && (
        <span className="muted">{` validated (${result === "fail" ? "the agent would ask for changes" : "the agent would approve"}): awaiting your review of its files`}</span>
      )}
    </>
  );
}

export function SpendSlots({
  extras,
  Slot,
}: {
  extras: BranchExtras | undefined;
  Slot: (props: SlotProps) => React.ReactElement;
}) {
  const spend = extras?.spend;
  return (
    <>
      <Slot id="cost" label="Cost" state={spend ? "ok" : "na"}>
        {spend === undefined ? (
          "loading spend…"
        ) : (
          <span title="Interactive sessions on this machine, from their transcripts at list prices, over all recorded spend">
            {formatUsd(spend.interactive_usd)}
            {spend.interactive_unpriced_calls > 0 && (
              <span className="muted">{" (some calls have no price)"}</span>
            )}
          </span>
        )}
      </Slot>
      <Slot
        id="agent_cost"
        label="Autonomous agent cost"
        state={spend ? "ok" : "na"}
      >
        {spend === undefined
          ? "loading spend…"
          : spend.autonomous_runs === 0
            ? "no runs"
            : `${runCost(spend.autonomous_usd)} over ${spend.autonomous_runs} run${spend.autonomous_runs === 1 ? "" : "s"}`}
      </Slot>
    </>
  );
}

/** Said when GitHub could not be asked and the decision rests on the saved lookup of the PR. */
function SavedLookupNote({ seconds }: { seconds: number | null }) {
  if (seconds === null) return null;
  return (
    <span className="muted">{` (GitHub could not be asked: from a saved lookup ${Math.max(1, Math.round(seconds / 60))} min old)`}</span>
  );
}
