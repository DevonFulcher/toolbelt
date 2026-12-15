// The view state (view, filters, sort) and its URL query string. Same
// parameters as the previous page: `view=stacked|aggregate|spend|agents|proposals|review|tasks|self`
// (`weeks=4|26|52` for the aggregate's window; 12 is the default, and
// `weekends=exclude` for its lead times; `days=1|30` for the spend view's tables, 7 is the default),
// `done=1`, `sort`/`dir`, `q`, `repo`, `root` (the branch id the
// Branches view is focused on) and the per-column
// filters. Only non-default values are written, so the default view is a
// bare URL.
import type { Blocker, FilterKey } from "../api/generated";
import { WORK_STATUSES, type WorkFilters } from "./workLayout";

export const VIEWS = ["stacked", "aggregate", "spend", "agents", "proposals", "review", "tasks", "self"] as const;
export type View = (typeof VIEWS)[number];

// The aggregate view's time windows, in weeks (the server's `WINDOWS`).
export const WINDOWS = [4, 12, 26, 52] as const;
export type Weeks = (typeof WINDOWS)[number];

// The spend view's breakdown windows, in days (the server's `BREAKDOWN_DAYS`).
export const SPEND_DAYS = [1, 7, 30] as const;
export type SpendDays = (typeof SPEND_DAYS)[number];

export const COLUMNS = [
  "repo",
  "branch",
  "next",
  "pr",
  "ci",
  "review",
  "comments",
  "merge",
  "task",
] as const;
export type Column = (typeof COLUMNS)[number];

// Columns with an exact-match value filter (the repo filter is separate: it
// scopes the whole view rather than hiding rows).
export const VALUE_FILTERS: readonly FilterKey[] = [
  "next",
  "pr",
  "ci",
  "review",
  "comments",
  "merge",
];

/**
 * Branches view's Blockers filter: a kind of blocker the branch is blocked
 * on (`Row.blockers` includes it), "none" for the done branches (blocked on
 * nothing), "" for any.
 */
export type BlockersFilter = "" | Blocker | "none";
export const BLOCKERS_FILTERS: readonly Blocker[] = ["me", "parked", "agent", "autonomous", "ci", "teammates"];

/**
 * The saved filters of the Branches view: buttons that set the Blockers filter,
 * nothing else; the filter is in the URL, so a preset is a bookmarkable link.
 * "Priorities" is what needs me.
 */
export const PRESETS: readonly { key: string; label: string; title: string; blockers: BlockersFilter }[] = [
  { key: "priorities", label: "Priorities", title: "Branches that need me", blockers: "me" },
  { key: "parked", label: "Parked", title: "Set aside until a time or until another branch is merged", blockers: "parked" },
  { key: "agent", label: "With an agent", title: "An agent session (or a person) has claimed it and is working on it", blockers: "agent" },
  { key: "autonomous", label: "Autonomous agent", title: "One of toolbelt's autonomous agents is working on it", blockers: "autonomous" },
  { key: "ci", label: "Waiting on CI", title: "Checks are running", blockers: "ci" },
  { key: "teammates", label: "Waiting on teammates", title: "A reviewer, a Slack post, or a parent PR that is waiting on one has the ball", blockers: "teammates" },
  { key: "done", label: "Done", title: "Merged or closed: blocked on nothing", blockers: "none" },
];

export interface ViewState {
  view: View;
  sort: Column | "";
  dir: "asc" | "desc";
  q: string;
  repo: string;
  next: string;
  pr: string;
  ci: string;
  review: string;
  comments: string;
  merge: string;
  /** Branches view only: see `BlockersFilter`. */
  blockers: BlockersFilter;
  /** "1" includes merged/closed branches, which are hidden by default. */
  done: "" | "1";
  /** Aggregate view only: how many weeks back it looks. */
  weeks: Weeks;
  /** Spend view only: how many days its by-model and by-task tables cover. */
  days: SpendDays;
  /** Aggregate view only: "exclude" drops Saturdays and Sundays from lead times. */
  weekends: "" | "exclude";
  /**
   * The branch id the Branches view is focused on (it
   * shows only its subtree); "" shows every stack from its root.
   */
  root: string;
  /** Review view only: the revisions `base...head` it shows the changes of, and the open file. */
  base: string;
  head: string;
  file: string;
  /** Agents view only: the run whose chat page is open ("" shows the agents' overview). */
  run: string;
  /** Tasks view only: its own filters (`q` is shared); URL params `status`, `priority`, `state`. */
  work: Omit<WorkFilters, "q">;
}

export const DEFAULT_STATE: ViewState = {
  view: "stacked",
  sort: "",
  dir: "asc",
  q: "",
  repo: "",
  next: "",
  pr: "",
  ci: "",
  review: "",
  comments: "",
  merge: "",
  blockers: "",
  done: "",
  weeks: 12,
  days: 7,
  weekends: "",
  root: "",
  base: "",
  head: "",
  file: "",
  run: "",
  work: { status: "open", priority: "", state: "" },
};

const isOneOf = <T extends string>(list: readonly T[], value: string | null): value is T =>
  value !== null && (list as readonly string[]).includes(value);

/**
 * Parses a query string. Unknown or retired keys (`view=timeline`, `kind`,
 * `order`, `group`) are ignored, so an old link just opens the default.
 * Legacy views: `view=grouped|cards` is the stacked view, `view=priorities`
 * the stacked view with the Priorities preset (`blockers=me`); the retired
 * table (`view=table|tree|flat`) opens the stacked view.
 */
export function parseState(search: string): ViewState {
  const params = new URLSearchParams(search);
  const state: ViewState = { ...DEFAULT_STATE };
  const view = params.get("view");
  if (isOneOf(VIEWS, view)) state.view = view;
  else if (view === "grouped" || view === "cards") state.view = "stacked";
  else if (view === "priorities") {
    state.view = "stacked";
    state.blockers = "me";
  }
  // `view=table|tree|flat` and anything unknown keep the default view.
  const sort = params.get("sort");
  if (isOneOf(COLUMNS, sort)) state.sort = sort;
  if (params.get("dir") === "desc") state.dir = "desc";
  state.q = params.get("q") ?? "";
  state.repo = params.get("repo") ?? "";
  for (const key of VALUE_FILTERS) state[key] = params.get(key) ?? "";
  const blockers = params.get("blockers");
  if (blockers === "none" || isOneOf(BLOCKERS_FILTERS, blockers)) state.blockers = blockers;
  if (params.get("done") === "1") state.done = "1";
  const weeks = Number(params.get("weeks"));
  if ((WINDOWS as readonly number[]).includes(weeks)) state.weeks = weeks as Weeks;
  const days = Number(params.get("days"));
  if ((SPEND_DAYS as readonly number[]).includes(days)) state.days = days as SpendDays;
  if (params.get("weekends") === "exclude") state.weekends = "exclude";
  state.root = params.get("root") ?? "";
  state.base = params.get("base") ?? "";
  state.head = params.get("head") ?? "";
  state.file = params.get("file") ?? "";
  state.run = state.view === "agents" ? (params.get("run") ?? "") : "";
  // The Tasks view's own filters; other views' links may carry unrelated keys of the same names.
  if (state.view === "tasks") {
    const status = params.get("status");
    state.work = {
      status: isOneOf(WORK_STATUSES, status) ? status : "open",
      priority: params.get("priority") ?? "",
      state: params.get("state") ?? "",
    };
  }
  return state;
}

export function serializeState(state: ViewState): string {
  const params = new URLSearchParams();
  if (state.view !== DEFAULT_STATE.view) params.set("view", state.view);
  if (state.sort) {
    params.set("sort", state.sort);
    if (state.dir !== DEFAULT_STATE.dir) params.set("dir", state.dir);
  }
  if (state.q) params.set("q", state.q);
  if (state.repo) params.set("repo", state.repo);
  for (const key of VALUE_FILTERS) {
    if (state[key]) params.set(key, state[key]);
  }
  if (state.view === "stacked" && state.blockers) params.set("blockers", state.blockers);
  if (state.done) params.set("done", "1");
  // The aggregate view's own window.
  if (state.view === "aggregate" && state.weeks !== DEFAULT_STATE.weeks) {
    params.set("weeks", String(state.weeks));
  }
  if (state.view === "aggregate" && state.weekends) params.set("weekends", state.weekends);
  // The spend view's own window.
  if (state.view === "spend" && state.days !== DEFAULT_STATE.days) {
    params.set("days", String(state.days));
  }
  if (state.root && state.view === "stacked") params.set("root", state.root);
  if (state.view === "review") {
    if (state.base) params.set("base", state.base);
    if (state.head) params.set("head", state.head);
    if (state.file) params.set("file", state.file);
  }
  if (state.view === "agents" && state.run) params.set("run", state.run);
  if (state.view === "tasks") {
    if (state.work.status !== "open") params.set("status", state.work.status);
    for (const key of ["priority", "state"] as const) {
      if (state.work[key]) params.set(key, state.work[key]);
    }
  }
  const text = params.toString();
  return text ? `?${text}` : "";
}
