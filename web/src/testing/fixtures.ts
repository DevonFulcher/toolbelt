// Builders for API payloads in tests. The catalog is the real one: the file
// the Python side generates (src/api/catalog.json), so the client is tested
// against exactly what the server serves.
import catalogJson from "../api/catalog.json";
import type {
  Blocker,
  Branch,
  BranchExtras,
  CardExtras,
  Catalog,
  LaneState,
  LoadedStatus,
  PrDetail,
  Repo,
  Snapshot,
} from "../api/generated";

export const catalog = catalogJson as unknown as Catalog;

export const NOW = Date.parse("2026-10-20T12:00:00Z");
export const MIN = 60 * 1000;
export const HOUR = 60 * MIN;
export const DAY = 24 * HOUR;
export const iso = (ms: number): string => new Date(ms).toISOString();
export const ago = (ms: number): string => iso(NOW - ms);

/** A lane's state as the server would send it; the label is the phase's own unless given. */
export function laneState(
  lane: LaneState["lane"],
  kind: LaneState["kind"],
  label?: string,
  detail = "",
): LaneState {
  return { lane, kind, label: label ?? catalog.lane_phases[kind].label, detail };
}

/** The one blocker a Next who is on, which is all a fixture's blockers say unless it sets them. */
const BLOCKER_OF_WHO: Record<LoadedStatus["next"]["who"], Blocker[]> = {
  you: ["me"],
  agent: ["agent"],
  auto: ["autonomous"],
  ci: ["ci"],
  others: ["teammates"],
  parked: ["parked"],
  none: [],
};

/** The lane states the server would send for a status (the lanes of its own: next, blockers, PR, review, CI, merge, threads). */
function laneStatesFor(status: Omit<LoadedStatus, "lane_states">): LaneState[] {
  const hasPr = status.pr !== "none";
  const review = hasPr ? status.review : "none";
  const humans = status.open_comments - status.open_comments_bot;
  return [
    laneState(
      "next",
      `next_${status.next.kind}`,
      status.next.label,
      status.next.would_be ? `would be: ${status.next.would_be.label}` : "",
    ),
    status.blockers.length
      ? laneState(
          "blockers",
          `blockers_${status.blockers[0]}`,
          status.blockers.map((blocker) => BLOCKER_NAMES[blocker]).join(" + "),
        )
      : laneState("blockers", "blockers_none"),
    laneState("pr", status.pr === "none" ? "pr_working" : `pr_${status.pr}`),
    laneState(
      "review",
      {
        none: "review_none",
        requested: "review_waiting",
        approved: "review_is_approved",
        reviewed: "review_is_changes_requested",
      }[review] as LaneState["kind"],
    ),
    laneState("ci", `ci_${status.ci}`),
    laneState("git", { conflicts: "git_conflicting", clean: "git_clean", none: "git_none" }[status.merge] as LaneState["kind"]),
    hasPr && status.open_comments
      ? laneState("comments", "comments_open", undefined, `${humans} from people, ${status.open_comments_bot} from bots`)
      : laneState("comments", "comments_none"),
  ];
}

const BLOCKER_NAMES: Record<Blocker, string> = {
  me: "Me",
  parked: "Parked",
  agent: "Agent",
  autonomous: "Autonomous",
  ci: "CI",
  teammates: "Teammates",
};

const defaultNext: LoadedStatus["next"] = {
  label: "Request review",
  who: "you",
  kind: "request_review",
  would_be: null,
};

export function pr(overrides: Partial<LoadedStatus> = {}): LoadedStatus {
  const base: Omit<LoadedStatus, "lane_states"> = {
    load: "loaded",
    pr: "open",
    pr_number: 5,
    pr_url: "https://github.com/o/r/pull/5",
    ci: "success",
    review: "none",
    merge: "clean",
    open_comments: 0,
    open_comments_bot: 0,
    open_comment_url: null,
    unacknowledged_comments: [],
    conflict: null,
    next: defaultNext,
    can_merge_without_review: false,
    review_pending: false,
    park: null,
    detail: null,
    ...overrides,
    blockers: overrides.blockers ?? BLOCKER_OF_WHO[(overrides.next ?? defaultNext).who],
  };
  return { ...base, lane_states: overrides.lane_states ?? laneStatesFor(base) };
}

/** `status` with more lane states (the server's own for Slack, claims, the merge queue, ...), after its own. */
export function withLaneStates(status: LoadedStatus, ...states: LaneState[]): LoadedStatus {
  const lanes = new Set(states.map((state) => state.lane));
  return {
    ...status,
    lane_states: [...status.lane_states.filter((state) => !lanes.has(state.lane)), ...states],
  };
}

export function noPr(): LoadedStatus {
  return pr({
    pr: "none",
    pr_number: null,
    pr_url: null,
    ci: "none",
    review: "none",
    merge: "none",
    next: { label: "Open PR", who: "you", kind: "open_pr", would_be: null },
  });
}

/** A task's card extras with no agent run, no spend and no history of any lane. */
export function branchExtras(id: string, overrides: Partial<BranchExtras> = {}): BranchExtras {
  return {
    id,
    lanes: [],
    lane_states: [],
    agent: {
      has_action: false,
      fetch_failure: null, from_saved_lookup_seconds: null,
      trigger: null,
      issues: [],
      reason: null,
      can_override: false,
      starting: false,
      start_error: null,
      latest_run: null,
      runs: 0,
      recent_runs: [],
      validation: { can_validate: false, validated: false, result: null, opening_pr: false, notice: null },
    },
    spend: { interactive_usd: 0, interactive_unpriced_calls: 0, autonomous_usd: 0, autonomous_runs: 0 },
    ...overrides,
  };
}

export function cardExtras(...branches: BranchExtras[]): CardExtras {
  return { branches, agents_decided_at: null, spend_read_at: null };
}

export function detail(overrides: Partial<PrDetail> = {}): PrDetail {
  return {
    title: "Add the thing",
    pr_age: { text: "5d", since: ago(5 * DAY) },
    draft_age: null,
    review_request_age: null,
    ci_failures: 0,
    additions: 12,
    deletions: 3,
    created: ago(5 * DAY),
    ended: null,
    is_draft: false,
    review_submissions: [],
    ...overrides,
  };
}

export const repo = (id: number, name: string, extra: Partial<Repo> = {}): Repo => ({
  id,
  name,
  path: `/work/${name}`,
  path_missing: false,
  ...extra,
});

/** A branch; `parent` is the parent's name in the same repo. */
export function branch(
  repoId: number,
  name: string,
  overrides: Partial<Branch> & { parent?: string | null } = {},
): Branch {
  const { parent = null, ...rest } = overrides;
  return {
    id: `${repoId}:${name}`,
    repo_id: repoId,
    name,
    removed: false,
    depth: parent ? 1 : 0,
    parent_id: parent ? `${repoId}:${parent}` : null,
    parent,
    order: 0,
    current: false,
    stack_pos: parent ? 2 : 1,
    stack_height: parent ? 2 : 1,
    children: [],
    task: null,
    task_fetchable: false,
    task_live: null,
    claim: { holders: [] },
    slack: null,
    merge_queue: null,
    sibling_conflicts: null,
    started_at: null,
    status: { load: "loading" },
    ...rest,
  };
}

/** A snapshot of `branches` (their `order` is set from their position). */
export function snapshot(branches: Branch[], repos: Repo[] = [repo(1, "api")], extra: Partial<Snapshot> = {}): Snapshot {
  return {
    version: 0,
    age: null,
    repos,
    branches: branches.map((b, order) => ({ ...b, order })),
    catalog,
    untracked: { state: "loaded", prs: [], truncated: false, hidden: 0 },
    fetched: [],
    extras: null,
    agents: null,
    proposals: null,
    spend: [],
    webhooks: [],
    filters: [
      { key: "next", label: "Next", options: [
        { value: "you", label: "Needs me" },
        { value: "agent", label: "With an agent" },
        { value: "auto", label: "Autonomous agent" },
        { value: "ci", label: "Waiting on CI" },
        { value: "others", label: "Waiting on others" },
        { value: "none", label: "Done" },
      ] },
      { key: "pr", label: "PR", options: ["none", "draft", "open", "merged", "closed"].map((v) => ({ value: v, label: v })) },
      { key: "ci", label: "CI", options: ["none", "running", "failed", "success"].map((v) => ({ value: v, label: v })) },
      { key: "review", label: "Review", options: ["none", "requested", "approved", "reviewed"].map((v) => ({ value: v, label: v })) },
      { key: "comments", label: "Comments", options: ["has comments", "none"].map((v) => ({ value: v, label: v })) },
      { key: "merge", label: "Merge", options: ["conflicts", "clean", "none"].map((v) => ({ value: v, label: v })) },
    ],
    ...extra,
  };
}
