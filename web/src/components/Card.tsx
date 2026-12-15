import {
  memo,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type ReactNode,
} from "react";
import type {
  BranchClaim,
  Catalog,
  BranchExtras,
  HolderState,
  LaneId,
  LaneState,
  Link,
  LiveStatus,
  LoadedStatus,
  MergeQueueInfo,
  SiblingConflict,
  SiblingConflictsInfo,
  RepoWebhook,
  SlackInfo,
  TimelineLane,
  Tone,
  ReviewProgress,
  ParkInfo,
  NextActionInfo,
} from "../api/generated";
import { acknowledgeComments } from "../api/client";
import { sessionLink } from "../logic/claimSession";
import { parkText } from "../logic/parkPicks";
import type { RailSegment } from "../logic/layout";
import { serializeState, type ViewState } from "../logic/viewState";
import { rollup, youText } from "../logic/rollup";
import { LOADING, subtreeIds } from "../store/selectors";
import { useApp, useAppStore } from "../store/StoreContext";
import { AgentSlots, RunDetail, SpendSlots } from "./CardAgentSlots";
import { CopyButton } from "./CopyButton";
import { EstimateValue } from "./EstimateValue";
import { MergeDialog } from "./MergeDialog";
import { MergeQueueControls } from "./MergeQueueControls";
import { AcknowledgeButton, AcknowledgeComments } from "./AcknowledgeControls";
import { DecisionsDialog } from "./DecisionsDialog";
import { RefreshButton } from "./RefreshButton";
import { ParkControls } from "./ParkControls";
import { BehindBaseControls } from "./BehindBaseControls";
import { RemoveBranchControls } from "./RemoveBranchControls";
import { ReviewProgressBar } from "./ReviewProgressBar";
import { SetParentControls } from "./SetParentControls";
import { SlackDialog } from "./SlackDialog";
import { Timeline } from "./Timeline";
import { WorktreeStateChips } from "./WorktreeStateChips";
import {
  Age,
  ExternalLink,
  Pill,
  PillButton,
  WHO_TEXT,
  WHO_TONE,
} from "./presentation";
import { useNow, useSecondNow } from "./useNow";
import { formatElapsed } from "../logic/format";
import "./card-conflicts.css";

/**
 * How to read a slot's value: `ok` (data), `na` (not applicable: muted) and
 * `gap` (missing but could be set: a little more visible).
 */
type SlotState = "ok" | "na" | "gap";

function Slot({
  id,
  label,
  state = "ok",
  children,
}: {
  id: string;
  label: string;
  state?: SlotState;
  children: ReactNode;
}) {
  return (
    <div className={`slot s-${id} v-${state}`} data-slot={id}>
      <span className="slot-label">{label}</span>
      <span className="slot-value">{children}</span>
    </div>
  );
}

/** A titled, bordered box of related slots (Git, PR, Task). ``aside`` sits at
 * the right of the title (how fresh the box's data is). */
function Group({
  id,
  title,
  aside,
  children,
}: {
  id: string;
  title: string;
  aside?: ReactNode;
  children: ReactNode;
}) {
  return (
    <div className={`group g-${id}`} role="group" aria-label={title}>
      <div className="group-title">
        <span>{title}</span>
        {aside}
      </div>
      <div className="group-slots">{children}</div>
    </div>
  );
}

/** Each lane's latest state of a branch: the loaded status's (PR, review, CI, Slack, ...) and the card extras' (agent runs, Jira). */
type LaneStates = ReadonlyMap<LaneId, LaneState>;

function laneStatesOf(
  status: LiveStatus,
  extras: BranchExtras | undefined,
): LaneStates {
  const states = [
    ...(status.load === "loaded" ? status.lane_states : []),
    ...(extras?.lane_states ?? []),
  ];
  return new Map(states.map((state) => [state.lane, state]));
}

/**
 * One slot of a lane: the lane's label (the timeline row's) and its latest
 * state as a pill in the colour the timeline draws that state in, muted while
 * the lane rests. The lane's own controls (`children`) follow the pill. A lane
 * with no state has no slot, unless there is a `placeholder` to say why (its
 * controls are then shown after it).
 */
function LaneSlot({
  id,
  catalog,
  states,
  placeholder,
  href,
  pillText,
  children,
}: {
  id: LaneId;
  catalog: Catalog;
  states: LaneStates;
  placeholder?: ReactNode;
  /** Where the pill goes when pressed (the place the state is shown on GitHub, Jira or Slack), if known. */
  href?: string | null;
  /** The pill's text when it says more than the state's label (the PR lane adds the number). */
  pillText?: string;
  children?: ReactNode;
}) {
  const spec = catalog.lanes.find((lane) => lane.id === id);
  if (!spec) throw new Error(`card: no catalog entry for lane "${id}"`);
  const state = states.get(id);
  if (!state) {
    return placeholder === undefined ? null : (
      <Slot id={id} label={spec.label} state="na">
        {placeholder}
        {children}
      </Slot>
    );
  }
  return (
    <Slot
      id={id}
      label={spec.label}
      state={spec.resting.includes(state.kind) ? "na" : "ok"}
    >
      <Pill
        tone={catalog.lane_phases[state.kind].tone}
        title={state.detail || undefined}
        href={href}
      >
        {pillText ?? state.label}
      </Pill>
      {children ? <> {children}</> : null}
    </Slot>
  );
}

/** A repo the user administers whose GitHub webhook is not working: it is only polled, so its cards are
 * slower to notice changes. Says why on hover. */
const WEBHOOK_LABEL: Record<RepoWebhook["state"], string> = {
  claimed: "webhook claimed elsewhere",
  leftover: "webhook blocked",
  blocked: "webhook blocked",
  failed: "webhook off",
  not_installed: "webhook off",
};

function WebhookProblem({ repoId }: { repoId: number }) {
  const webhook = useApp((s) => s.webhooks[repoId]);
  if (webhook === undefined) return null;
  return (
    <span
      className="hook-problem"
      title={`You administer this repo, but its webhook is not working: ${webhook.problem}`}
    >
      {WEBHOOK_LABEL[webhook.state]}
    </span>
  );
}

/** How old a box's data is, in seconds ("updated 12s ago", counting up), amber once it is older than
 * ``staleAfter`` seconds. ``at`` is when it was last read (ms), if ever. */
function Freshness({
  at,
  staleAfter,
  title,
  error,
}: {
  at: number | null | undefined;
  staleAfter: number;
  title: string;
  /** Why the latest read failed: the data is then as old as ``at``, and the box says so. */
  error?: string;
}) {
  const now = useSecondNow();
  if (at === null || at === undefined) {
    return (
      <span
        className={`fresh${error ? " stale" : ""}`}
        title={error ? `${title} Latest attempt failed: ${error}.` : title}
      >
        {error ? `not read yet (${error})` : "not read yet"}
      </span>
    );
  }
  const seconds = Math.max((now - at) / 1000, 0);
  return (
    <span
      className={`fresh${seconds > staleAfter || error ? " stale" : ""}`}
      title={error ? `${title} Latest attempt failed: ${error}.` : title}
    >
      {`updated ${Math.floor(seconds)}s ago`}
      {error ? ` (${error})` : ""}
    </span>
  );
}

/** True for a moment after `value` changes (not on first render). */
function useFlashOnChange(value: unknown): boolean {
  const last = useRef(value);
  const [flash, setFlash] = useState(false);
  useEffect(() => {
    if (last.current === value) return undefined;
    last.current = value;
    setFlash(true);
    const timer = window.setTimeout(() => setFlash(false), 1500);
    return () => window.clearTimeout(timer);
  }, [value]);
  return flash;
}

export interface CardProps {
  id: string;
  /** Stack depth to indent by (stacked view only). */
  depth: number;
  rails: RailSegment[];
}

export function Rails({ rails }: { rails: RailSegment[] }) {
  if (rails.length === 0) return null;
  return (
    <div className="card-rail" aria-hidden="true">
      {rails.map((segment) => (
        <i
          key={segment.col}
          className="rail-seg"
          data-kind={segment.kind}
          style={{ "--col": segment.col } as CSSProperties}
        />
      ))}
    </div>
  );
}

const sameRails = (a: RailSegment[], b: RailSegment[]): boolean =>
  a.length === b.length &&
  a.every((s, i) => s.col === b[i].col && s.kind === b[i].kind);

export const Card = memo(
  function Card(props: CardProps) {
    const { id, depth, rails } = props;
    const store = useAppStore();
    // Branches view only: where "focus on this subtree" goes (not offered at
    // the current focus root).
    const focusHref = useApp((s) =>
      s.view.view === "stacked" && s.view.root !== id
        ? serializeState({ ...s.view, root: id })
        : null,
    );
    const branch = useApp((s) => s.branchesById[id]);
    // Branches view only: any card can be collapsed into a stub (with what is
    // stacked below it).
    const stackedView = useApp((s) => s.view.view === "stacked");
    const descendants = useApp((s) => subtreeIds(s, id).length - 1);
    const repo = useApp((s) =>
      branch ? s.reposById[branch.repo_id] : undefined,
    );
    const status = useApp((s) => s.statuses[id]) ?? LOADING;
    const task = useApp((s) => s.tasks[id]) ?? null;
    const slack = useApp((s) => s.slacks[id]) ?? null;
    const mergeQueue = useApp((s) => s.mergeQueues[id]) ?? null;
    const siblings = useApp((s) => s.siblingConflicts[id]) ?? null;
    const claim = useApp((s) => s.claims[id]) ?? NO_CLAIM;
    const extras = useApp((s) => s.extras[id]);
    const decidedAt = useApp((s) => s.decidedAt);
    const spendReadAt = useApp((s) => s.spendReadAt);
    const fetchedAt = useApp((s) => s.fetchedAt[id]);
    const fetchError = useApp((s) => s.fetchError[id]);
    const catalog = useApp((s) => s.catalog);
    const flashed = useFlashOnChange(status);
    const now = useNow();
    const states = useMemo(
      () => laneStatesOf(status, extras),
      [status, extras],
    );
    const laneStates = useMemo(() => [...states.values()], [states]);
    if (!branch || !repo || !catalog) return null;

    const classes = ["card"];
    if (flashed) classes.push("flash");
    const hasChildren = branch.children.length > 0;
    // A merged PR means the task is done: its age stops being interesting.
    const taskDone = status.load === "loaded" && status.pr === "merged";
    // Why every live slot is empty while there is no status to show.
    const note =
      status.load === "loaded" ? null : unloadedNote(status, repo.path_missing);

    // Next to the card (outside it, in the stacked list's gutter): collapses
    // this card and everything below it into a stub (`Stub` has the way back).
    const tab = stackedView ? (
      <FoldTab
        id={id}
        name={branch.name}
        descendants={descendants}
        folded={false}
      />
    ) : null;

    return (
      <article
        className={classes.join(" ")}
        data-id={id}
        style={{ "--depth": depth } as CSSProperties}
      >
        <Rails rails={rails} />
        {tab}
        <Group id="git" title="Git">
          <Slot id="repo" label="Repo">
            <span className="repo-chip" title={repo.path}>
              {repo.name}
            </span>
            <WebhookProblem repoId={repo.id} />
          </Slot>
          <Slot id="branch" label="Branch">
            <span className="name-copy">
              <span className={`branch${branch.current ? " current" : ""}`}>
                {branch.name}
              </span>
              <CopyButton text={branch.name} what="branch name" />
            </span>{" "}
            {/* Not for a lone branch: there is no stack to see. */}
            {focusHref !== null && hasChildren && (
              <a
                className="stack-open"
                href={focusHref}
                title="Show only this branch and what is stacked on it"
                onClick={(event) => {
                  event.preventDefault();
                  store.getState().focusRoot(id);
                }}
              >
                focus on this subtree →
              </a>
            )}{" "}
            <div className="branch-actions">
              <ReviewInToolbeltLink id={id} />
              {extras?.behind_base && !branch.removed && (
                <BehindBaseControls id={id} info={extras.behind_base} />
              )}
              {extras?.set_parent && (
                <SetParentControls
                  id={id}
                  name={branch.name}
                  info={extras.set_parent}
                />
              )}
              {extras?.remove && (
                <RemoveBranchControls
                  id={id}
                  name={branch.name}
                  info={extras.remove}
                />
              )}
            </div>
          </Slot>
          <Slot
            id="ancestors"
            label="Ancestors"
            state={branch.removed ? "na" : "ok"}
          >
            {branch.removed ? NO_BRANCH : String(branch.depth)}
          </Slot>
          <Slot
            id="descendants"
            label="Descendants"
            state={branch.removed ? "na" : "ok"}
          >
            {branch.removed ? NO_BRANCH : String(descendants)}
          </Slot>
          {extras?.worktree_state && !branch.removed && (
            <Slot id="worktree" label="Worktree">
              <WorktreeStateChips state={extras.worktree_state} />
            </Slot>
          )}
        </Group>
        <Group
          id="pr"
          title="PR"
          aside={
            branch.removed ? undefined : (
              <>
                <RefreshButton id={id} />{" "}
                <Freshness
                  at={fetchedAt}
                  error={fetchError}
                  // Merged and closed PRs are looked up every 5 minutes, the rest every 20 seconds.
                  staleAfter={
                    taskDone ||
                    (status.load === "loaded" && status.pr === "closed")
                      ? 900
                      : 90
                  }
                  title="When this PR's status was last looked up on GitHub. It is checked about every 20 seconds while this page is open (every 5 minutes for merged and closed PRs, and for repos whose webhooks are forwarded here). The status shown is kept across restarts."
                />
              </>
            )
          }
        >
          <PrSlots
            status={status}
            note={note}
            catalog={catalog}
            states={states}
          />
        </Group>
        <Group id="task" title="Task">
          <NextSlot
            id={id}
            status={status}
            note={note}
            catalog={catalog}
            states={states}
            slack={slack}
            slackPosting={slack ? slack.posting || slack.publishing : false}
            queue={mergeQueue}
          />
          <LaneSlot
            id="blockers"
            catalog={catalog}
            states={states}
            placeholder={note}
          />
          <LaneSlot id="park" catalog={catalog} states={states}>
            {status.load === "loaded" && (
              <>
                {status.park && (
                  <ParkChips
                    park={status.park}
                    wouldBe={status.next.would_be}
                  />
                )}
                {status.next.kind !== "done" &&
                  status.next.kind !== "acknowledge" && (
                    <ParkControls
                      id={id}
                      name={branch.name}
                      park={status.park}
                    />
                  )}
              </>
            )}
          </LaneSlot>
          <Slot
            id="task_age"
            label="Task age"
            state={taskDone ? "na" : branch.started_at ? "ok" : "gap"}
          >
            {taskDone ? (
              "n/a (PR merged)"
            ) : branch.started_at ? (
              <Age
                text={formatElapsed(
                  (now - Date.parse(branch.started_at)) / 1000,
                )}
                since={branch.started_at}
              />
            ) : (
              "no start recorded"
            )}
          </Slot>
          <Slot
            id="estimate"
            label="Estimated finish"
            state={extras?.estimate?.known ? "ok" : "na"}
          >
            {branch.removed ? (
              NO_BRANCH
            ) : (
              <EstimateValue extras={extras} now={now} branch={branch.name} />
            )}
          </Slot>
          <Slot id="task" label="Task" state={branch.task ? "ok" : "gap"}>
            {branch.task ? (
              <>
                {branch.task.href ? (
                  <ExternalLink href={branch.task.href}>
                    {branch.task.label}
                  </ExternalLink>
                ) : (
                  branch.task.label
                )}
                <CopyButton text={branch.task.label} what="task key" />
              </>
            ) : (
              "no task linked"
            )}
          </Slot>
          <Slot
            id="task_title"
            label="Task title"
            state={task?.state === "info" ? "ok" : "na"}
          >
            {task?.state === "info" ? (
              task.title
            ) : task?.state === "unavailable" ? (
              <span className="task-warn" title={task.reason}>
                details unavailable ⚠
              </span>
            ) : branch.task && branch.task_fetchable ? (
              "loading…"
            ) : (
              "–"
            )}
          </Slot>
          <LaneSlot
            id="jira"
            catalog={catalog}
            states={states}
            href={branch.task?.href}
          />
          <LaneSlot
            id="slack"
            catalog={catalog}
            states={states}
            href={slack?.posted ? slack.thread_link : null}
          >
            {slack && <SlackStatus slack={slack} />}
          </LaneSlot>
          <Slot
            id="slack_age"
            label="Post age"
            state={slack?.last_at ? "ok" : "na"}
          >
            {slack?.last_at ? (
              <Age
                text={formatElapsed((now - Date.parse(slack.last_at)) / 1000)}
                since={slack.last_at}
              />
            ) : (
              "–"
            )}
          </Slot>
          <Slot
            id="assigned_review"
            label="Assigned Review"
            state={slack?.assignee ? "ok" : "na"}
          >
            {slack ? (
              <>
                {slack.assignee ? (
                  <span className="assignee-name" title={slack.assignee}>
                    {slack.assignee}
                  </span>
                ) : (
                  <Pill tone="gray">not assigned</Pill>
                )}
                {slack.posted &&
                  !slack.posting &&
                  status.load === "loaded" &&
                  (status.pr === "open" || status.pr === "draft") && (
                    <ReassignButton id={id} />
                  )}
              </>
            ) : (
              "–"
            )}
          </Slot>
          <LaneSlot id="merge_queue" catalog={catalog} states={states}>
            {mergeQueue && <MergeQueueControls id={id} queue={mergeQueue} />}
          </LaneSlot>
          <LaneSlot id="decision" catalog={catalog} states={states}>
            {states.get("decision")?.kind === "decision_pending" && (
              <DecisionsButton id={id} session={sessionLink(claim)} />
            )}
          </LaneSlot>
          <LaneSlot id="personal_review" catalog={catalog} states={states}>
            {states.get("personal_review")?.kind ===
              "personal_review_waiting" &&
              (extras?.agent.validation.opening_pr ? (
                <Pill
                  tone={WHO_TONE.ci}
                  title="Pushing the branch and opening its PR"
                >
                  Opening PR…
                </Pill>
              ) : (
                <PersonalReviewButton id={id} />
              ))}
          </LaneSlot>
          <Slot
            id="review_progress"
            label="Review progress"
            state={extras?.review_progress ? "ok" : "na"}
          >
            {branch.removed ? (
              NO_BRANCH
            ) : extras?.review_progress ? (
              <ReviewProgressLink id={id} progress={extras.review_progress} />
            ) : (
              "–"
            )}
          </Slot>
          <LaneSlot id="siblings" catalog={catalog} states={states}>
            {siblings && <SiblingConflictSummary siblings={siblings} />}
          </LaneSlot>
        </Group>
        {!branch.removed && (
          <>
            <Group
              id="agent"
              title="Agent"
              aside={
                <span className="group-asides">
                  <Freshness
                    at={decidedAt}
                    staleAfter={60}
                    title="When the autonomous agents last decided what to do with every task (every few seconds). The server pushes each change here."
                  />
                  <Freshness
                    at={spendReadAt}
                    staleAfter={180}
                    title="When the session transcripts were last read for spend (about once a minute). The server pushes each change here."
                  />
                </span>
              }
            >
              {/* Claims are pushed on their own, so a holder can be known before the lane's state is. */}
              <LaneSlot
                id="claim"
                catalog={catalog}
                states={states}
                placeholder={claim.holders.length > 0 ? note : undefined}
              >
                <ClaimChips claim={claim} />
              </LaneSlot>
              <AgentSlots
                extras={extras}
                branchId={id}
                Slot={Slot}
                runState={
                  <LaneSlot
                    id="agent"
                    catalog={catalog}
                    states={states}
                    placeholder={
                      extras === undefined ? "loading agent info…" : undefined
                    }
                  >
                    {extras?.agent.latest_run && (
                      <RunDetail run={extras.agent.latest_run} />
                    )}
                  </LaneSlot>
                }
              />
              <SpendSlots extras={extras} Slot={Slot} />
            </Group>
          </>
        )}
        <div className="g-timeline">
          <TimelineSlot
            status={status}
            note={note}
            startedAt={branch.started_at}
            catalog={catalog}
            lanes={extras?.lanes ?? []}
            laneStates={laneStates}
            now={now}
          />
        </div>
      </article>
    );
  },
  (a, b) => a.id === b.id && a.depth === b.depth && sameRails(a.rails, b.rails),
);

/** What a removed branch's card says where a git or worktree fact would be. */
const NO_BRANCH = "n/a (branch removed)";

const LOOKUP_FAILED = "gh could not look up this branch's PR";

/** What an unloaded card's live slots say instead of a value. */
function unloadedNote(
  status: Exclude<LiveStatus, LoadedStatus>,
  pathMissing: boolean,
): ReactNode {
  if (pathMissing) return "repo path missing";
  if (status.load === "failed") {
    return (
      <span className="error" title={LOOKUP_FAILED}>
        status unavailable
      </span>
    );
  }
  return "loading…";
}

/** The Next slot (the Task group's first): the Next lane's latest state and
 * the buttons of the action that is next. */
function NextSlot({
  id,
  status,
  note,
  catalog,
  states,
  slack,
  slackPosting,
  queue,
}: {
  id: string;
  status: LiveStatus;
  note: ReactNode;
  catalog: Catalog;
  states: LaneStates;
  /** Slack configuration and posting state for this branch. */
  slack: SlackInfo | null;
  /** A message about the PR is being posted in Slack in the background. */
  slackPosting: boolean;
  /** Where the PR stands in the merge queue (``null``: nothing to say). */
  queue: MergeQueueInfo | null;
}) {
  if (status.load !== "loaded") {
    return (
      <Slot id="next" label="Next" state="na">
        {note}
      </Slot>
    );
  }
  const { would_be: wouldBe } = status.next;
  const next = states.get("next");
  if (!next) throw new Error("card: a loaded status has no Next lane state");
  const merging = queue?.queued || queue?.merging;
  return (
    <Slot id="next" label="Next">
      {status.next.kind === "merge" && !merging ? (
        <MergeButton id={id} status={status} />
      ) : status.next.kind === "review" ? (
        <ReviewNextButton
          id={id}
          label={next.label}
          tone={catalog.lane_phases[next.kind].tone}
        />
      ) : status.next.kind === "acknowledge" ? (
        <AcknowledgeButton
          request={() => acknowledgeComments(id, status.pr_number)}
        />
      ) : status.next.kind === "publish" && slack !== null ? (
        <SlackButton
          id={id}
          status={status}
          posting={slackPosting}
          publishing
        />
      ) : status.next.kind === "post_slack" ? (
        <SlackButton
          id={id}
          status={status}
          posting={slackPosting}
          publishing
        />
      ) : status.next.kind === "bump_slack" ? (
        <SlackButton id={id} status={status} posting={slackPosting} />
      ) : status.next.kind === "address_review" ? (
        <Pill
          tone={catalog.lane_phases[next.kind].tone}
          title={reviewLinkTitle(status)}
          href={reviewLinkHref(status)}
        >
          {next.label}
        </Pill>
      ) : (
        <Pill
          tone={catalog.lane_phases[next.kind].tone}
          title={status.next.kind}
        >
          {next.label}
        </Pill>
      )}{" "}
      <span className="card-next-who muted">
        {wouldBe ? `would be: ${wouldBe.label}` : WHO_TEXT[status.next.who]}
      </span>
      {status.next.kind === "acknowledge" && (
        <AcknowledgeComments comments={status.unacknowledged_comments} />
      )}
      {status.next.kind !== "merge" &&
        status.can_merge_without_review &&
        !merging && <MergeButton id={id} status={status} />}
      {/* A draft can be published whatever else comes first (failing CI, comments,
       *  conflicts): the endpoint does not look at them. */}
      {status.pr === "draft" &&
        slack !== null &&
        !status.review_pending &&
        status.next.kind !== "publish" &&
        status.next.kind !== "publishing" && (
          <SlackButton
            id={id}
            status={status}
            posting={slackPosting}
            publishing
          />
        )}
    </Slot>
  );
}

/** When and why a parked branch comes back, and, in red, what needs you anyway
 *  (a failing check, a conflict or requested changes do not end a park). */
function ParkChips({
  park,
  wouldBe,
}: {
  park: ParkInfo;
  wouldBe: NextActionInfo["would_be"] | undefined;
}) {
  const text = parkText(park);
  const urgent = wouldBe != null && URGENT_WHILE_PARKED.includes(wouldBe.kind);
  return (
    <>
      <div className="park-chip">
        <Pill tone="gray" title={text.note || undefined}>
          {text.until}
        </Pill>
        {text.note && <span className="muted"> {text.note}</span>}
      </div>
      {urgent && (
        <div className="park-chip">
          <Pill
            tone="red"
            title="A park does not hide a broken PR: this is yours whenever you are back"
          >
            {`Needs you: ${wouldBe.label}`}
          </Pill>
        </div>
      )}
    </>
  );
}

const URGENT_WHILE_PARKED: readonly string[] = [
  "fix_ci",
  "resolve_conflicts",
  "address_review",
];

/** Other open tasks whose branch does not merge cleanly with this one. Loud
 *  (red) for a PR in review or ready to merge, quiet (gray) for the rest;
 *  conflicts inherited from the parents and heads that could not be tried are
 *  amber/gray as never clean. */
function SiblingConflictSummary({
  siblings,
}: {
  siblings: SiblingConflictsInfo;
}) {
  const [open, setOpen] = useState(false);
  const popupId = useId();
  const trigger = useRef<HTMLButtonElement>(null);
  const close = useRef<HTMLButtonElement>(null);
  const closePopup = (): void => {
    setOpen(false);
    trigger.current?.focus();
  };
  useEffect(() => {
    if (!open) return;
    const closeOnEscape = (event: KeyboardEvent): void => {
      if (event.key === "Escape") {
        setOpen(false);
        trigger.current?.focus();
      }
    };
    close.current?.focus();
    document.addEventListener("keydown", closeOnEscape);
    return () => document.removeEventListener("keydown", closeOnEscape);
  }, [open]);
  const risks = siblings.conflicts;
  const direct = risks.some((conflict) => conflict.state === "conflict");
  const inherited = risks.some((conflict) => conflict.state === "inherited");
  const tone: "red" | "amber" | "gray" =
    !siblings.prominent || !siblings.head_known || (!direct && !inherited)
      ? "gray"
      : direct
        ? "red"
        : "amber";
  const label = !siblings.head_known
    ? "Conflict check unavailable"
    : `${risks.length} merge ${risks.length === 1 ? "risk" : "risks"}`;

  return (
    <span className="sibling-conflicts">
      <PillButton
        ref={trigger}
        tone={tone}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? popupId : undefined}
        aria-label={`Show conflict details: ${label}`}
        onClick={() => setOpen((before) => !before)}
      >
        {label}
      </PillButton>
      {open && (
        <div
          id={popupId}
          className="sibling-conflicts-popup"
          role="dialog"
          aria-label="Conflict details"
        >
          <div className="sibling-conflicts-popup-head">
            <h3>Conflict details</h3>
            <button
              ref={close}
              type="button"
              className="sibling-conflicts-close"
              onClick={closePopup}
            >
              Close
            </button>
          </div>
          {!siblings.head_known && (
            <p className="sibling-conflicts-note">
              This branch’s head commit is not in the local repo, so its merges
              with other open tasks could not be checked.
            </p>
          )}
          {risks.length === 0 && siblings.head_known ? (
            <p className="sibling-conflicts-note">
              No conflicting tasks were found.
            </p>
          ) : (
            <ul>
              {risks.map((conflict) => (
                <ConflictDetail key={conflict.branch_id} conflict={conflict} />
              ))}
            </ul>
          )}
        </div>
      )}
    </span>
  );
}

function ConflictDetail({ conflict }: { conflict: SiblingConflict }) {
  const description =
    conflict.state === "unknown"
      ? "Could not check this task because its head commit is not available."
      : conflict.state === "inherited"
        ? "Conflict inherited through its parent branches."
        : "Conflicts directly with this branch.";
  return (
    <li className="sibling-conflict-detail">
      <strong>{conflict.name}</strong>
      <p>{description}</p>
      {conflict.files.length > 0 && (
        <>
          <span className="sibling-conflicts-files-label">
            Conflicting files
          </span>
          <ul>
            {conflict.files.map((file) => (
              <li key={file}>
                <code>{file}</code>
              </li>
            ))}
            {conflict.more > 0 && (
              <li>{`and ${conflict.more} more ${conflict.more === 1 ? "file" : "files"}`}</li>
            )}
          </ul>
        </>
      )}
    </li>
  );
}

/** Next is Merge: a button that opens a dialog asking whether to land the PR
 * with `toolbelt git merge`. The branch leaves the page when the merge syncs the
 * stack. */
/** Also offered beside any next action on a repo whose config allows merging
 * without review (``can_merge_without_review``). */
function MergeButton({ id, status }: { id: string; status: LoadedStatus }) {
  const [open, setOpen] = useState(false);
  const target =
    status.pr_number !== null ? `PR #${status.pr_number}` : "this PR";
  return (
    <>
      <PillButton
        solid
        aria-haspopup="dialog"
        title="Asks before running toolbelt git merge for this PR"
        onClick={() => setOpen(true)}
      >
        Merge
      </PillButton>
      {open && (
        <MergeDialog id={id} target={target} onClose={() => setOpen(false)} />
      )}
    </>
  );
}

const LAST_KIND_LABEL = {
  post: "Posted in Slack",
  bump: "Bumped in Slack",
  reassign: "Reassigned in Slack",
} as const;

/** What the Slack lane's pill does not say: a link to the thread once posted,
 * "Posting…" while a post is in the background, and why the last one failed or
 * what Slack's copy lacked. */
function SlackStatus({ slack }: { slack: SlackInfo }) {
  return (
    <>
      {slack.publishing ? (
        "Publishing PR…"
      ) : slack.posting ? (
        "Posting in Slack…"
      ) : slack.posted && slack.thread_link ? (
        <span className="muted">
          {LAST_KIND_LABEL[slack.last_kind ?? "post"]}
        </span>
      ) : null}
      {slack.notice && !slack.posting && !slack.publishing && (
        <span className="error" role="alert">
          {` ${slack.notice}`}
        </span>
      )}
    </>
  );
}

/** A posted PR: asks someone else to review it, in its Slack thread, without waiting
 * for its bump to be due. Opens the message to confirm; nothing is sent until then. */
function ReassignButton({ id }: { id: string }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      {" "}
      <PillButton
        aria-haspopup="dialog"
        title="Ask someone else to review it, in its Slack thread"
        onClick={() => setOpen(true)}
      >
        Reassign
      </PillButton>
      {open && <SlackDialog id={id} reassign onClose={() => setOpen(false)} />}
    </>
  );
}

/** "Review in toolbelt": opens the Review tab of the branch against its parent
 * or against origin/main for a branch with no parent. */
function ReviewInToolbeltLink({ id }: { id: string }) {
  const store = useAppStore();
  const branch = useApp((s) => s.branchesById[id]);
  const view = useApp((s) => s.view);
  // A stack root has no parent: it is compared with the default branch.
  const base = branch.parent ?? "origin/main";
  const target: ViewState = {
    ...view,
    view: "review",
    repo: String(branch.repo_id),
    base,
    head: branch.name,
    file: "",
  };
  return (
    <a
      className="pill pill-button tone-gray"
      href={serializeState(target)}
      title={`Open what ${branch.name} changes against ${base} in the Review tab`}
      onClick={(event) => {
        event.preventDefault();
        store.getState().setView(target);
      }}
    >
      Review in toolbelt
    </a>
  );
}

/** How much of the branch's diff against its parent is viewed in the Review tab (the same numbers as its top bar): a link that opens it. */
function ReviewProgressLink({
  id,
  progress,
}: {
  id: string;
  progress: ReviewProgress;
}) {
  const store = useAppStore();
  const branch = useApp((s) => s.branchesById[id]);
  const view = useApp((s) => s.view);
  const target: ViewState = {
    ...view,
    view: "review",
    repo: String(branch.repo_id),
    base: progress.base,
    head: branch.name,
    file: "",
  };
  return (
    <a
      className="review-progress-link"
      href={serializeState(target)}
      title={`${progress.viewed_files} / ${progress.files} files acknowledged against ${progress.base}. Open it in the Review tab`}
      onClick={(event) => {
        event.preventDefault();
        store.getState().setView(target);
      }}
    >
      <ReviewProgressBar
        added={progress.added}
        deleted={progress.deleted}
        totalLines={progress.total_lines}
        remainingLines={progress.remaining_lines}
      />
    </a>
  );
}

/** The Next of a branch whose review is not finished: a link that opens its Review tab (against its parent, or origin/main for a stack root), where its files are acknowledged. The PR is opened or published once every file is. */
function ReviewNextButton({
  id,
  label,
  tone,
}: {
  id: string;
  label: string;
  tone: Tone;
}) {
  const store = useAppStore();
  const branch = useApp((s) => s.branchesById[id]);
  const view = useApp((s) => s.view);
  const base = branch.parent ?? "origin/main";
  const target: ViewState = {
    ...view,
    view: "review",
    repo: String(branch.repo_id),
    base,
    head: branch.name,
    file: "",
  };
  return (
    <a
      className={`pill pill-button pill-solid tone-${tone}`}
      href={serializeState(target)}
      title={`Review what ${branch.name} changes against ${base}: acknowledge every file, then publish it`}
      onClick={(event) => {
        event.preventDefault();
        store.getState().setView(target);
      }}
    >
      {label}
    </a>
  );
}

/** A validated branch: a link that opens the Review view of the branch against
 * its parent, where it is approved (which opens the PR) or sent back. */
function PersonalReviewButton({ id }: { id: string }) {
  const store = useAppStore();
  const branch = useApp((s) => s.branchesById[id]);
  const view = useApp((s) => s.view);
  if (branch.parent === null) return null;
  const target: ViewState = {
    ...view,
    view: "review",
    repo: String(branch.repo_id),
    base: branch.parent,
    head: branch.name,
    file: "",
  };
  return (
    <a
      className="pill pill-button pill-solid tone-green"
      href={serializeState(target)}
      title={`Read what ${branch.name} changes against ${branch.parent}, then approve it or request changes`}
      onClick={(event) => {
        event.preventDefault();
        store.getState().setView(target);
      }}
    >
      Review the changes
    </a>
  );
}

/** The question an agent asked: a button that opens it, to answer or delete. */
function DecisionsButton({
  id,
  session,
}: {
  id: string;
  session: Link | null;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <PillButton
        solid
        aria-haspopup="dialog"
        title="An agent asked a question about this task: answer it (or delete it)"
        onClick={() => setOpen(true)}
      >
        Answer
      </PillButton>
      {open && (
        <DecisionsDialog
          id={id}
          session={session}
          onClose={() => setOpen(false)}
        />
      )}
    </>
  );
}

/** Opens the confirmed Slack message flow; draft PRs are published by its endpoint. */
function SlackButton({
  id,
  status,
  posting,
  publishing = false,
}: {
  id: string;
  status: LoadedStatus;
  posting: boolean;
  publishing?: boolean;
}) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <PillButton
        solid
        aria-haspopup="dialog"
        disabled={posting}
        title={
          posting
            ? publishing
              ? "Publishing the PR and posting in Slack"
              : "Being posted in the background"
            : "Shows the message to post; nothing is sent until you confirm it"
        }
        onClick={() => setOpen(true)}
      >
        {posting
          ? publishing
            ? "Publishing PR…"
            : "Posting in Slack…"
          : publishing
            ? "Publish PR"
            : status.next.label}
      </PillButton>
      {open && (
        <SlackDialog
          id={id}
          onClose={() => setOpen(false)}
          publish={publishing}
        />
      )}
    </>
  );
}

const NO_CLAIM: BranchClaim = { holders: [] };

const HOLDER_TEXT: Record<HolderState, string> = {
  working: "working",
  idle: "idle",
  blocked: "blocked on you",
};
const HOLDER_TONE: Record<HolderState, Tone> = {
  working: "purple",
  idle: "gray",
  blocked: "amber",
};

/** Who holds a claim on the branch: a chip per holder (state, age, and the
 * session's link). Working holders are also the reason for "With an agent". */
function ClaimChips({ claim }: { claim: BranchClaim }) {
  if (claim.holders.length === 0) return null;
  return (
    <span className="claim-chips">
      {claim.holders.map((holder) => {
        const who =
          holder.kind === "human"
            ? "claimed by you"
            : holder.kind === "autonomous"
              ? "autonomous agent"
              : "agent";
        const text =
          holder.kind === "human" ? who : `${who} ${HOLDER_TEXT[holder.state]}`;
        const title = holder.stale
          ? "Not heard from for a while: it may be hung (tt task release to take it back)"
          : `${holder.holder}, since ${holder.age.text} ago`;
        const label = holder.stale ? `${text} (stale)` : text;
        // What it is running now (or last ran), from its claim file.
        const doing = holder.activity;
        const running = doing?.open
          ? `${doing.tool}${doing.detail ? `: ${doing.detail}` : ""}`
          : null;
        return (
          <span
            key={holder.holder}
            className={`pill claim-chip tone-${holder.stale ? "red" : HOLDER_TONE[holder.state]}`}
            data-state={holder.state}
            title={
              doing
                ? `${title}\n${doing.open ? "Running" : "Last ran"} ${doing.tool}${doing.detail ? `: ${doing.detail}` : ""}`
                : title
            }
          >
            {holder.link?.href ? (
              <a href={holder.link.href} title={title}>
                {label}
              </a>
            ) : (
              label
            )}
            {running !== null && holder.state === "working" && (
              <span className="claim-activity">{` · ${running.length > 48 ? `${running.slice(0, 47)}…` : running}`}</span>
            )}
          </span>
        );
      })}
    </span>
  );
}

/** The lanes the PR group shows, in its order. */
const PR_LANES: LaneId[] = ["pr", "review", "ci", "git", "comments"];

/** Every slot of the PR group; each says why when it has no value. */
function PrSlots({
  status,
  note,
  catalog,
  states,
}: {
  status: LiveStatus;
  note: ReactNode;
  catalog: Catalog;
  states: LaneStates;
}) {
  if (status.load !== "loaded") {
    return (
      <>
        <Slot id="title" label="PR title" state="na">
          {note}
        </Slot>
        {PR_LANES.map((lane) => (
          <LaneSlot
            key={lane}
            id={lane}
            catalog={catalog}
            states={states}
            placeholder={note}
          />
        ))}
        <Slot id="conflict_commit" label="Conflict commit" state="na">
          {note}
        </Slot>
        <UnavailableSlots note={note} />
      </>
    );
  }
  return <LoadedPrSlots status={status} catalog={catalog} states={states} />;
}

/** The timeline, in its own box below the groups. */
function TimelineSlot({
  status,
  note,
  startedAt,
  catalog,
  lanes,
  laneStates,
  now,
}: {
  status: LiveStatus;
  note: ReactNode;
  startedAt: string | null;
  catalog: Catalog;
  lanes: readonly TimelineLane[];
  laneStates: readonly LaneState[];
  now: number;
}) {
  return (
    <Slot
      id="timeline"
      label="Timeline"
      state={status.load === "loaded" ? "ok" : "na"}
    >
      {status.load === "loaded" ? (
        <Timeline
          status={status}
          startedAt={startedAt}
          catalog={catalog}
          lanes={lanes}
          laneStates={laneStates}
          now={now}
        />
      ) : (
        note
      )}
    </Slot>
  );
}

/** Where the review comments are: the one unresolved thread a person started,
 * else (several, or none known) the PR. `null` without a PR link. */
function reviewLinkHref(status: LoadedStatus): string | null {
  return status.open_comment_url ?? status.pr_url;
}

function reviewLinkTitle(status: LoadedStatus): string {
  return status.open_comment_url !== null
    ? "open the review comment on GitHub"
    : "open the PR on GitHub";
}

function LoadedPrSlots({
  status,
  catalog,
  states,
}: {
  status: LoadedStatus;
  catalog: Catalog;
  states: LaneStates;
}) {
  const { detail } = status;
  const hasPr = status.pr !== "none";
  const reviewSubmissions = detail?.review_submissions ?? [];
  const reviewText = reviewSubmissions.length > 0 && (
    <details className="review-submissions">
      <summary>{`Read review text (${reviewSubmissions.length})`}</summary>
      {reviewSubmissions.map((submission) => (
        <div
          className="review-submission"
          key={`${submission.submitted_at}-${submission.author}`}
        >
          <span className="review-submission-author">{submission.author}</span>
          <p className="review-submission-body">{submission.body}</p>
        </div>
      ))}
    </details>
  );
  const commentsHref = reviewLinkHref(status);
  const checksHref = status.pr_url ? `${status.pr_url}/checks` : null;
  const humanComments = status.open_comments - status.open_comments_bot;
  return (
    <>
      <Slot id="title" label="PR title" state={detail && hasPr ? "ok" : "na"}>
        {detail && hasPr ? (
          <span title={detail.title}>{detail.title}</span>
        ) : hasPr ? (
          "PR details unavailable"
        ) : (
          "no PR"
        )}
      </Slot>
      <LaneSlot
        id="pr"
        catalog={catalog}
        states={states}
        href={status.pr_url}
        pillText={
          status.pr_url && status.pr_number !== null && states.get("pr")
            ? `${states.get("pr")?.label} #${status.pr_number}`
            : undefined
        }
      >
        {status.pr_url && <CopyButton text={status.pr_url} what="PR URL" />}
      </LaneSlot>
      <LaneSlot
        id="review"
        catalog={catalog}
        states={states}
        href={status.pr_url}
      >
        {reviewText}
      </LaneSlot>
      <LaneSlot id="ci" catalog={catalog} states={states} href={checksHref}>
        {null}
      </LaneSlot>
      <LaneSlot
        id="git"
        catalog={catalog}
        states={states}
        href={status.pr_url}
      />
      <LaneSlot
        id="comments"
        catalog={catalog}
        states={states}
        href={status.open_comments > 0 ? commentsHref : null}
      >
        {humanComments > 0 && (
          <Pill
            tone="amber"
            title={reviewLinkTitle(status)}
            href={commentsHref}
          >
            {`${humanComments} from people`}
          </Pill>
        )}
        {humanComments > 0 && status.open_comments_bot > 0 && " "}
        {status.open_comments_bot > 0 && (
          <Pill
            tone="amber"
            title="unresolved review threads a bot (Copilot) started"
            href={status.pr_url}
          >
            {`${status.open_comments_bot} from bots`}
          </Pill>
        )}
      </LaneSlot>

      {status.conflict ? (
        <Slot id="conflict_commit" label="Conflict commit">
          <ConflictCommit conflict={status.conflict} />
        </Slot>
      ) : (
        <Slot id="conflict_commit" label="Conflict commit" state="na">
          {hasPr ? "no conflict" : "no PR"}
        </Slot>
      )}

      {hasPr && detail ? (
        <>
          <Slot id="lines" label="Lines">
            <span title="lines added and deleted">
              <span className="lines-added">{`+${detail.additions}`}</span>{" "}
              <span className="lines-deleted">{`-${detail.deletions}`}</span>
            </span>
          </Slot>
          <Slot id="pr_age" label="PR age">
            <Age {...detail.pr_age} />
          </Slot>
          {detail.draft_age ? (
            <Slot id="in_draft" label="In draft">
              <Age {...detail.draft_age} />
            </Slot>
          ) : (
            <Slot id="in_draft" label="In draft" state="na">
              <Pill tone="gray">not a draft</Pill>
            </Slot>
          )}
          {detail.review_request_age ? (
            <Slot id="review_requested" label="Review requested">
              <Age {...detail.review_request_age} />
            </Slot>
          ) : (
            <Slot id="review_requested" label="Review requested" state="na">
              <Pill tone="gray">not requested</Pill>
            </Slot>
          )}
          <Slot id="ci_failures" label="CI failures">
            <Pill tone={detail.ci_failures ? "red" : "green"} href={checksHref}>
              {`${detail.ci_failures} failure${detail.ci_failures === 1 ? "" : "s"}`}
            </Pill>
          </Slot>
        </>
      ) : (
        <UnavailableSlots note={hasPr ? "PR details unavailable" : "no PR"} />
      )}
    </>
  );
}

/** Where a branch's conflict comes from: the commit (a link to it when the PR
 *  is known), what it is stopped on, and the files that conflict. */
function ConflictCommit({
  conflict,
}: {
  conflict: NonNullable<LoadedStatus["conflict"]>;
}) {
  const short = conflict.sha.slice(0, 7);
  const shown = conflict.files.slice(0, 3);
  const hidden = conflict.files.length - shown.length;
  const where =
    conflict.source === "rebase"
      ? `rebase stopped here${conflict.step !== null && conflict.steps !== null ? `, commit ${conflict.step} of ${conflict.steps}` : ""}`
      : conflict.source === "merge"
        ? "merge stopped here"
        : "first commit that conflicts with the base";
  return (
    <span
      title={
        conflict.files.length > 0
          ? `conflicts in ${conflict.files.join(", ")}`
          : undefined
      }
    >
      {conflict.url ? (
        <ExternalLink href={conflict.url}>{short}</ExternalLink>
      ) : (
        short
      )}
      {` ${conflict.subject} `}
      <span className="muted">{`(${where}${conflict.files.length > 0 ? `: ${shown.join(", ")}${hidden > 0 ? ` and ${hidden} more` : ""}` : ""})`}</span>
    </span>
  );
}

/** The PR-detail slots of a card that has no PR (or no detail), each saying why. */
function UnavailableSlots({ note }: { note: ReactNode }) {
  const keys: [string, string][] = [
    ["lines", "Lines"],
    ["pr_age", "PR age"],
    ["in_draft", "In draft"],
    ["review_requested", "Review requested"],
    ["ci_failures", "CI failures"],
  ];
  return (
    <>
      {keys.map(([key, label]) => (
        <Slot key={key} id={key} label={label} state="na">
          {note}
        </Slot>
      ))}
    </>
  );
}

/** The gutter button beside a stacked card or stub that collapses it (and what is
 *  stacked below it) into a stub, or expands the stub again. */
function FoldTab({
  id,
  name,
  descendants,
  folded,
}: {
  id: string;
  name: string;
  descendants: number;
  folded: boolean;
}) {
  const store = useAppStore();
  const what =
    descendants > 0
      ? `${name} and ${descendants} descendant${descendants === 1 ? "" : "s"}`
      : name;
  return (
    <button
      type="button"
      className="fold-tab"
      aria-expanded={!folded}
      aria-label={`${folded ? "Expand" : "Collapse"} ${what}`}
      title={
        folded
          ? "Show this branch as a card again"
          : descendants > 0
            ? "Collapse this branch and what is stacked below it into one line"
            : "Collapse this branch into one line"
      }
      onClick={() => store.getState().toggleFold(id)}
    >
      <span aria-hidden="true">{folded ? "▸" : "▾"}</span>
    </button>
  );
}

/**
 * The slim, one-row stand-in, in place in its stack (at its depth, with its
 * rails), for a branch that is not drawn as a card: a finished ancestor or one
 * the filters leave out, or one the user collapsed (`folded`; it carries the
 * expand button). A collapsed branch with branches stacked below it also says
 * how many it stands for and what they wait on.
 */
export const Stub = memo(function Stub({
  id,
  depth,
  rails,
  folded = false,
}: {
  id: string;
  depth: number;
  rails: RailSegment[];
  folded?: boolean;
}) {
  const branch = useApp((s) => s.branchesById[id]);
  const repo = useApp((s) =>
    branch ? s.reposById[branch.repo_id] : undefined,
  );
  const status = useApp((s) => s.statuses[id]) ?? LOADING;
  const descendants = useApp((s) => subtreeIds(s, id).length - 1);
  // The roll-up of the branch and what is below it, as JSON so the selector
  // returns a primitive.
  const rolled = useApp((s) =>
    folded && descendants > 0
      ? JSON.stringify(rollup(subtreeIds(s, id), (key) => s.statuses[key]))
      : "",
  );
  // Each hidden descendant with its level below this branch, in tree order, as
  // JSON so the selector returns a primitive.
  const below = useApp((s) => {
    if (!folded) return "";
    const out: { id: string; name: string; level: number }[] = [];
    const walk = (parent: string, level: number) => {
      for (const child of s.branchesById[parent]?.children ?? []) {
        out.push({
          id: child.id,
          name: s.branchesById[child.id]?.name ?? child.id,
          level,
        });
        walk(child.id, level + 1);
      }
    };
    walk(id, 1);
    return JSON.stringify(out);
  });
  if (!branch || !repo) return null;
  const text =
    status.load === "loaded" && status.pr !== "none"
      ? `${status.pr_number !== null ? `#${status.pr_number} ` : ""}${status.pr}`
      : "no PR";
  const summary = rolled
    ? (JSON.parse(rolled) as ReturnType<typeof rollup>)
    : null;
  return (
    <StubRow
      id={id}
      depth={depth}
      rails={rails}
      folded={folded}
      title={
        folded
          ? "Collapsed by you"
          : "Not shown as a card: finished, or left out by the filters. Kept so the stack stays whole."
      }
    >
      {folded && (
        <FoldTab id={id} name={branch.name} descendants={descendants} folded />
      )}
      <span>↳</span>
      <span className="repo-chip">{repo.name}</span>
      <span className="branch">{branch.name}</span>
      <span>{text}</span>
      {summary && (
        <div
          className="rollup"
          role="group"
          aria-label="This branch and everything stacked below it"
        >
          <span className="rollup-count">{`${summary.total} branches`}</span>
          {summary.you.length > 0 && (
            <Pill
              tone={WHO_TONE.you}
              title="What needs you in this branch and below"
            >
              {`${WHO_TEXT.you}: ${youText(summary.you)}`}
            </Pill>
          )}
          {summary.agent > 0 && (
            <Pill
              tone={WHO_TONE.agent}
            >{`${WHO_TEXT.agent}: ${summary.agent}`}</Pill>
          )}
          {summary.auto > 0 && (
            <Pill
              tone={WHO_TONE.auto}
            >{`${WHO_TEXT.auto}: ${summary.auto}`}</Pill>
          )}
          {summary.ci > 0 && (
            <Pill tone={WHO_TONE.ci}>{`${WHO_TEXT.ci}: ${summary.ci}`}</Pill>
          )}
          {summary.others > 0 && (
            <Pill
              tone={WHO_TONE.others}
            >{`${WHO_TEXT.others}: ${summary.others}`}</Pill>
          )}
          {summary.parked > 0 && (
            <Pill
              tone={WHO_TONE.parked}
            >{`${WHO_TEXT.parked}: ${summary.parked}`}</Pill>
          )}
          {summary.done > 0 && (
            <Pill
              tone={WHO_TONE.none}
            >{`${WHO_TEXT.none}: ${summary.done}`}</Pill>
          )}
          {summary.loading > 0 && (
            <Pill tone="gray">{`loading: ${summary.loading}`}</Pill>
          )}
        </div>
      )}
      {below && (
        <ul
          className="stub-below"
          aria-label="Collapsed branches stacked below"
        >
          {(
            JSON.parse(below) as { id: string; name: string; level: number }[]
          ).map((d) => (
            <li key={d.id} style={{ "--level": d.level } as CSSProperties}>
              <span>↳</span> <span className="branch">{d.name}</span>
            </li>
          ))}
        </ul>
      )}
    </StubRow>
  );
});

/** The slim stub's box, in place in its tree at `depth` with its rails; the
 *  Branches and Tasks views fill it with their own text. */
export function StubRow({
  id,
  depth,
  rails,
  folded = false,
  title,
  children,
}: {
  id: string;
  depth: number;
  rails: RailSegment[];
  folded?: boolean;
  title: string;
  children: ReactNode;
}) {
  return (
    <div
      className="card-stub"
      data-id={id}
      data-folded={folded ? "true" : undefined}
      title={title}
      style={{ "--depth": depth } as CSSProperties}
    >
      <Rails rails={rails} />
      {children}
    </div>
  );
}
