// The client's one store (Zustand): the snapshot, the live patches applied to
// it, the view state (filters, sort, view, mode) and per-card UI state.
//
// The live stream writes to it from outside React (`live/stream.ts`); the URL
// is kept in step with the view state by `syncUrl`. Components subscribe with
// per-branch selectors (`state.statuses[id]`), and the snapshot is applied
// with structural sharing (an unchanged branch keeps its object), so a status
// patch re-renders only that branch's card.
import { createStore, type StoreApi } from "zustand/vanilla";
import type {
  Agents,
  ProposalList,
  SelfReview,
  BranchExtras,
  CardExtras,
  FetchedBranch,
  RepoWebhook,
  MergeQueueInfo,
  SiblingConflictsInfo,
  SlackInfo,
  Spend,
  Branch,
  BranchClaim,
  Catalog,
  ClaimPatch,
  FilterSpec,
  LiveStatus,
  Repo,
  ReviewCommentEvent,
  ReviewViewedEvent,
  ReviewSubmitEvent,
  Snapshot,
  TaskLive,
  UntrackedPrs,
  WorkItem,
} from "../api/generated";
import type { ConnectionState } from "../live/connection";
import type { ReviewOutcome } from "../logic/reviewComments";
import { NEW_WORK, workOpDone, type WorkAction, type WorkBase, type WorkOp } from "../logic/workOps";
import { DEFAULT_STATE, type View, type ViewState } from "../logic/viewState";
import { runningBuild } from "../live/build";
import {
  chatFromPage,
  chatHasRun,
  chatWithErrorDismissed,
  chatWithEvent,
  chatWithSend,
  chatWithSendFailed,
  chatWithSendStatus,
} from "../logic/runChat/chatState";
import type { ConversationEvent, ConversationPage, PendingSend, RunChat } from "../logic/runChat/types";

/** A branch without its live parts (those are patched separately). */
export type StaticBranch = Omit<Branch, "status" | "task_live" | "claim" | "slack" | "merge_queue" | "sibling_conflicts">;

/** Remembered between visits (a convenience only: the URL is the state). */
export interface Preferences {
  loadCollapsed(): string[];
  saveCollapsed(keys: string[]): void;
  /** The ids of the stacked cards whose descendants are collapsed. */
  loadFolded(): string[];
  saveFolded(ids: string[]): void;
}

export interface AppState {
  /** A snapshot has been loaded. */
  ready: boolean;
  /** The snapshot could not be fetched (and no earlier one is shown). */
  error: string | null;
  repos: Repo[];
  reposById: Record<number, Repo>;
  /** In the server's order (repos by name, each repo depth-first). */
  branches: StaticBranch[];
  branchesById: Record<string, StaticBranch>;
  statuses: Record<string, LiveStatus>;
  /** Who holds a claim on each branch (live holders only). */
  claims: Record<string, BranchClaim>;
  /** Where each branch's PR stands in Slack (absent: Slack is off, or no PR yet). */
  slacks: Record<string, SlackInfo>;
  /** Where each branch's PR stands in the merge queue (absent: nothing to say). */
  mergeQueues: Record<string, MergeQueueInfo>;
  /** How a branch's head merges with the other open tasks' (absent: cleanly). */
  siblingConflicts: Record<string, SiblingConflictsInfo>;
  /** Only for branches whose task the configured tracker owns. */
  tasks: Record<string, TaskLive>;
  /** When (ms) each branch's PR status was last looked up on GitHub. */
  fetchedAt: Record<string, number>;
  /** The repos (by id) the user administers whose GitHub webhook is not working. */
  webhooks: Record<number, RepoWebhook>;
  /** Why a branch's latest lookup failed (what its card shows is then the last good one). */
  fetchError: Record<string, string>;
  /** What the cards show beyond the PR status (the agents' view of each
   * branch and what each task has cost), pushed by the server. */
  extras: Record<string, BranchExtras>;
  /** When (ms) the agents last decided every task and spend was last read:
   * how old the Agent and Spend boxes' data is. */
  decidedAt: number | null;
  spendReadAt: number | null;
  /** The Agents view's data, pushed (``null`` until the server has worked it out). */
  agentsView: Agents | null;
  /** The Proposals view's data, pushed (``null`` until the server has worked it out). */
  proposalsView: ProposalList | null;
  /** The Self view's data, pushed (`null` until the page has it). */
  selfReviewView: SelfReview | null;
  /** The Tasks view's work items, pushed (``null`` until fetched). */
  work: WorkItem[] | null;
  /** Writes to tasks that were sent and have not shown up yet, or failed, by task id (`NEW_WORK` for a create). */
  workOps: Record<string, WorkOp>;
  /** The latest event about the review submitted from the Review view of a branch, by `repo:head`. */
  reviewSubmits: Record<string, ReviewOutcome>;
  /** How many `review_comment` events came for the branch's comments, by `repo:head`: the Review view reads them again when it changes. */
  reviewCommentEvents: Record<string, number>;
  /** How many `review_viewed` events came for a branch's Viewed marks, by `repo:head`: the Review view reads the marks again when it changes. */
  reviewViewedEvents: Record<string, number>;
  /** The Tasks view's "New task" form is open. */
  workFormOpen: boolean;
  /** A task to scroll to and focus once it is drawn (the one just created). */
  workFocus: string | null;
  /** The Spend view's data by window (days), pushed. */
  spendViews: Record<number, Spend>;
  /** The chat page's data for each run that was opened, by run id. */
  runChats: Record<string, RunChat>;
  catalog: Catalog | null;
  filters: FilterSpec[];
  /** Open PRs of the user's that are not tracked branches (links only). */
  untracked: UntrackedPrs;
  /** The latest event version seen (the snapshot's, then each event's). */
  version: number | null;
  /** `Date.now()` of the last refresh we know about. */
  updatedAt: number | null;
  connection: ConnectionState;
  /** The server serves a newer build than this page runs: reload to get it. */
  outOfDate: boolean;

  view: ViewState;
  /** Keys of the collapsed card sections. */
  collapsed: string[];
  /** Branches view: cards whose descendants are hidden. */
  folded: string[];

  // -- actions --
  applySnapshot(snapshot: Snapshot, now?: number): void;
  setSnapshotError(message: string): void;
  statusChanged(
    branchId: string,
    status: LiveStatus,
    v: number,
    slack?: SlackInfo | null,
    mergeQueue?: MergeQueueInfo | null,
    siblingConflicts?: SiblingConflictsInfo | null,
  ): void;
  taskChanged(branchId: string, task: TaskLive, v: number): void;
  /** Claims changed on some branches: their claim and re-derived status. */
  claimsChanged(patches: ClaimPatch[], v: number): void;
  /** A polling pass finished; ``fetched`` are the branches it looked up. */
  refreshed(v: number, fetched: FetchedBranch[]): void;
  untrackedChanged(untracked: UntrackedPrs, v: number): void;
  extrasChanged(extras: CardExtras, v?: number): void;
  agentsChanged(agents: Agents, v?: number): void;
  proposalsChanged(proposals: ProposalList, v?: number): void;
  selfReviewChanged(selfReview: SelfReview, v?: number): void;
  workChanged(items: WorkItem[], v?: number): void;
  /** A write to task `key` is about to be sent: its button reads in progress at once. */
  workActionStarted(key: string, action: WorkAction, base: Omit<WorkBase, "ids">): void;
  /** The write failed (the request was refused, or the server said why afterwards). */
  workActionFailed(key: string, reason: string): void;
  /** The server reported (as an event) that a write to `itemId` did not happen. */
  workFailed(itemId: string, reason: string): void;
  /** The server said how a review submitted from the Review view is going. */
  reviewSubmitted(event: ReviewSubmitEvent): void;
  /** A comment on a branch's diff moved on towards an agent's answer. */
  reviewCommentChanged(event: ReviewCommentEvent): void;
  reviewViewedChanged(event: ReviewViewedEvent): void;
  /** Drop the failure (or the in-progress mark) of `key`. */
  workActionDismissed(key: string): void;
  setWorkFormOpen(open: boolean): void;
  clearWorkFocus(): void;
  spendChanged(spend: Spend[], v?: number): void;
  webhooksChanged(webhooks: RepoWebhook[], v?: number): void;
  /** A page of a run's conversation was fetched (``earlier``: the page before the loaded ones). */
  runChatLoaded(runId: string, page: ConversationPage, earlier?: boolean): void;
  /** The server pushed new or changed entries of a run's conversation. */
  runChatEvent(event: ConversationEvent, v?: number): void;
  /** A message was sent from the chat: it shows at once, marked sending. */
  runSendStarted(runId: string, send: PendingSend): void;
  runSendStatus(runId: string, localId: string, status: PendingSend["status"]): void;
  /** A send was refused or failed (``localId`` null: the server's event names only the run). */
  runSendFailed(runId: string, localId: string | null, reason: string): void;
  runSendErrorDismissed(runId: string): void;
  /** Opens a run's chat page (the URL follows). */
  openRun(runId: string): void;
  /** ``build``: which build of the page the server serves now. */
  hello(v: number, ageSeconds: number | null, build?: string | null): void;
  setConnection(state: ConnectionState): void;
  /** Replaces the view state (the URL follows). */
  setView(view: ViewState): void;
  /**
   * Focuses the Branches view on a branch ("" shows the
   * whole stack), optionally switching to another view at the same time.
   */
  focusRoot(root: string, view?: View): void;
  toggleFold(id: string): void;
  toggleSection(key: string): void;
  expandSection(key: string): void;
}

const same = (a: unknown, b: unknown): boolean => JSON.stringify(a) === JSON.stringify(b);

/** The store's parts of the snapshot's lookup times and errors. */
function fetchedState(fetched: FetchedBranch[]): Pick<AppState, "fetchedAt" | "fetchError"> {
  const fetchedAt: Record<string, number> = {};
  const fetchError: Record<string, string> = {};
  for (const f of fetched) {
    if (f.fetched_at !== null) fetchedAt[f.branch_id] = Date.parse(f.fetched_at);
    if (f.error !== null) fetchError[f.branch_id] = f.error;
  }
  return { fetchedAt, fetchError };
}

/** The store's parts of a ``CardExtras`` payload. */
function extrasState(extras: CardExtras): Pick<AppState, "extras" | "decidedAt" | "spendReadAt"> {
  return {
    extras: Object.fromEntries(extras.branches.map((branch) => [branch.id, branch])),
    decidedAt: extras.agents_decided_at ? Date.parse(extras.agents_decided_at) : null,
    spendReadAt: extras.spend_read_at ? Date.parse(extras.spend_read_at) : null,
  };
}

const webhooksByRepo = (webhooks: RepoWebhook[]): Record<number, RepoWebhook> =>
  Object.fromEntries(webhooks.map((webhook) => [webhook.repo_id, webhook]));

const spendByWindow = (spend: Spend[]): Record<number, Spend> =>
  Object.fromEntries(spend.map((s) => [s.breakdown_days, s]));

/** `next` with every value that equals the one in `prev` replaced by it. */
function share<T>(prev: Record<string, T>, next: Record<string, T>): Record<string, T> {
  const out: Record<string, T> = {};
  for (const [key, value] of Object.entries(next)) {
    out[key] = key in prev && same(prev[key], value) ? prev[key] : value;
  }
  return out;
}

export const noPreferences: Preferences = {
  loadCollapsed: () => [],
  saveCollapsed: () => {},
  loadFolded: () => [],
  saveFolded: () => {},
};

export interface StoreInit {
  view?: ViewState;
  preferences?: Preferences;
  clock?: () => number;
}

export type AppStore = StoreApi<AppState>;

export function createAppStore(init: StoreInit = {}): AppStore {
  const preferences = init.preferences ?? noPreferences;
  const clock = init.clock ?? Date.now;
  return createStore<AppState>((set, get) => ({
    ready: false,
    error: null,
    repos: [],
    reposById: {},
    branches: [],
    branchesById: {},
    statuses: {},
    claims: {},
    slacks: {},
    mergeQueues: {},
    siblingConflicts: {},
    tasks: {},
    fetchedAt: {},
    fetchError: {},
    webhooks: {},
    extras: {},
    decidedAt: null,
    spendReadAt: null,
    agentsView: null,
    proposalsView: null,
    selfReviewView: null,
    work: null,
    workOps: {},
    reviewSubmits: {},
    reviewCommentEvents: {},
    reviewViewedEvents: {},
    workFormOpen: false,
    workFocus: null,
    spendViews: {},
    runChats: {},
    catalog: null,
    filters: [],
    untracked: { state: "loading" },
    version: null,
    updatedAt: null,
    connection: "connecting",
    outOfDate: false,
    view: init.view ?? DEFAULT_STATE,
    collapsed: preferences.loadCollapsed(),
    folded: preferences.loadFolded(),

    applySnapshot(snapshot, now = clock()) {
      const prev = get();
      const statuses: Record<string, LiveStatus> = {};
      const tasks: Record<string, TaskLive> = {};
      const claims: Record<string, BranchClaim> = {};
      const slacks: Record<string, SlackInfo> = {};
      const mergeQueues: Record<string, MergeQueueInfo> = {};
      const siblingConflicts: Record<string, SiblingConflictsInfo> = {};
      const statics: StaticBranch[] = [];
      for (const { status, task_live, claim, slack, merge_queue, sibling_conflicts, ...rest } of snapshot.branches) {
        statuses[rest.id] = status;
        claims[rest.id] = claim;
        if (slack) slacks[rest.id] = slack;
        if (merge_queue) mergeQueues[rest.id] = merge_queue;
        if (sibling_conflicts) siblingConflicts[rest.id] = sibling_conflicts;
        if (task_live) tasks[rest.id] = task_live;
        const before = prev.branchesById[rest.id];
        statics.push(before && same(before, rest) ? before : rest);
      }
      const branchesById = Object.fromEntries(statics.map((b) => [b.id, b]));
      // A focus root that is not (or no longer) a branch is dropped.
      const view =
        prev.view.root && !(prev.view.root in branchesById) ? { ...prev.view, root: "" } : prev.view;
      set({
        ready: true,
        error: null,
        view,
        repos: same(prev.repos, snapshot.repos) ? prev.repos : snapshot.repos,
        reposById: Object.fromEntries(snapshot.repos.map((repo) => [repo.id, repo])),
        branches: statics,
        branchesById,
        statuses: share(prev.statuses, statuses),
        tasks: share(prev.tasks, tasks),
        claims: share(prev.claims, claims),
        slacks: share(prev.slacks, slacks),
        mergeQueues: share(prev.mergeQueues, mergeQueues),
        siblingConflicts: share(prev.siblingConflicts, siblingConflicts),
        ...fetchedState(snapshot.fetched),
        webhooks: webhooksByRepo(snapshot.webhooks),
        ...(snapshot.extras ? extrasState(snapshot.extras) : {}),
        agentsView: snapshot.agents ?? prev.agentsView,
        proposalsView: snapshot.proposals ?? prev.proposalsView,
        // A chat that was still working may have moved on (or ended) while
        // events were missed: its tail is asked for again.
        runChats: Object.fromEntries(Object.entries(prev.runChats).map(([key, chat]) => [key, chat.running ? { ...chat, stale: true } : chat])),
        spendViews: snapshot.spend.length > 0 ? spendByWindow(snapshot.spend) : prev.spendViews,
        catalog: prev.catalog && same(prev.catalog, snapshot.catalog) ? prev.catalog : snapshot.catalog,
        filters: same(prev.filters, snapshot.filters) ? prev.filters : snapshot.filters,
        untracked: same(prev.untracked, snapshot.untracked) ? prev.untracked : snapshot.untracked,
        // A restarted server counts from 0 again: take the snapshot's.
        version: snapshot.version,
        updatedAt: snapshot.age === null ? prev.updatedAt : now - snapshot.age * 1000,
      });
    },

    setSnapshotError(message) {
      set({ error: message });
    },

    statusChanged(branchId, status, v, slack, mergeQueue, siblingConflicts) {
      const state = get();
      // Already reflected in the snapshot this page was built from.
      if (state.version !== null && v <= state.version) return;
      const before = state.statuses[branchId];
      let slacks = state.slacks;
      if (slack !== undefined && !same(slacks[branchId] ?? null, slack)) {
        slacks = { ...slacks };
        if (slack === null) delete slacks[branchId];
        else slacks[branchId] = slack;
      }
      let mergeQueues = state.mergeQueues;
      if (mergeQueue !== undefined && !same(mergeQueues[branchId] ?? null, mergeQueue)) {
        mergeQueues = { ...mergeQueues };
        if (mergeQueue === null) delete mergeQueues[branchId];
        else mergeQueues[branchId] = mergeQueue;
      }
      let siblings = state.siblingConflicts;
      if (siblingConflicts !== undefined && !same(siblings[branchId] ?? null, siblingConflicts)) {
        siblings = { ...siblings };
        if (siblingConflicts === null) delete siblings[branchId];
        else siblings[branchId] = siblingConflicts;
      }
      set({
        version: v,
        updatedAt: clock(),
        statuses:
          before && same(before, status) ? state.statuses : { ...state.statuses, [branchId]: status },
        slacks,
        mergeQueues,
        siblingConflicts: siblings,
      });
    },

    taskChanged(branchId, task, v) {
      const state = get();
      if (state.version !== null && v <= state.version) return;
      const before = state.tasks[branchId];
      set({
        version: v,
        tasks: before && same(before, task) ? state.tasks : { ...state.tasks, [branchId]: task },
      });
    },

    claimsChanged(patches, v) {
      const state = get();
      if (state.version !== null && v <= state.version) return;
      const statuses = { ...state.statuses };
      const claims = { ...state.claims };
      for (const patch of patches) {
        if (!(patch.branch_id in state.branchesById)) continue;
        if (!same(statuses[patch.branch_id], patch.status)) statuses[patch.branch_id] = patch.status;
        if (!same(claims[patch.branch_id], patch.claim)) claims[patch.branch_id] = patch.claim;
      }
      set({ version: v, statuses, claims });
    },

    refreshed(v, fetched) {
      const state = get();
      if (state.version !== null && v <= state.version) return;
      const fetchedAt = { ...state.fetchedAt };
      const fetchError = { ...state.fetchError };
      for (const f of fetched) {
        if (f.fetched_at !== null) fetchedAt[f.branch_id] = Date.parse(f.fetched_at);
        if (f.error === null) delete fetchError[f.branch_id];
        else fetchError[f.branch_id] = f.error;
      }
      set({ version: v, updatedAt: clock(), fetchedAt, fetchError });
    },

    extrasChanged(extras, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      set({ ...(v === undefined ? {} : { version: v }), ...extrasState(extras) });
    },

    agentsChanged(agents, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      set({ ...(v === undefined ? {} : { version: v }), agentsView: agents });
    },

    proposalsChanged(proposals, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      set({ ...(v === undefined ? {} : { version: v }), proposalsView: proposals });
    },

    selfReviewChanged(selfReview, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      set({ ...(v === undefined ? {} : { version: v }), selfReviewView: selfReview });
    },

    workChanged(items, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      // Every action the new list shows done ends (a failed one stays until dismissed).
      let workOps = state.workOps;
      let workFocus = state.workFocus;
      for (const [key, op] of Object.entries(workOps)) {
        const { done, created } = workOpDone(op, key, items);
        if (!done) continue;
        if (workOps === state.workOps) workOps = { ...workOps };
        delete workOps[key];
        if (created) workFocus = created;
      }
      set({ ...(v === undefined ? {} : { version: v }), work: items, workOps, workFocus });
    },

    workActionStarted(key, action, base) {
      const ids = (get().work ?? []).map((item) => item.id);
      set({ workOps: { ...get().workOps, [key]: { action, error: null, base: { ...base, ids } } } });
    },

    workActionFailed(key, reason) {
      const op = get().workOps[key];
      set({ workOps: { ...get().workOps, [key]: { action: null, error: reason, base: op?.base ?? { ids: [] } } } });
    },

    reviewSubmitted(event) {
      const key = `${event.repo_id}:${event.head}`;
      const n = (get().reviewSubmits[key]?.n ?? 0) + 1;
      set({
        version: event.v,
        reviewSubmits: { ...get().reviewSubmits, [key]: { n, state: event.state, reason: event.reason, url: event.url } },
      });
    },

    reviewCommentChanged(event) {
      const key = `${event.repo_id}:${event.head}`;
      set({
        version: event.v,
        reviewCommentEvents: { ...get().reviewCommentEvents, [key]: (get().reviewCommentEvents[key] ?? 0) + 1 },
      });
    },

    reviewViewedChanged(event) {
      const key = `${event.repo_id}:${event.head}`;
      set({
        version: event.v,
        reviewViewedEvents: { ...get().reviewViewedEvents, [key]: (get().reviewViewedEvents[key] ?? 0) + 1 },
      });
    },

    workFailed(itemId, reason) {
      const ops = get().workOps;
      // A create has no id on the page yet: its failure lands on the form.
      const key = itemId in ops ? itemId : NEW_WORK in ops ? NEW_WORK : itemId;
      get().workActionFailed(key, reason);
    },

    workActionDismissed(key) {
      const rest = { ...get().workOps };
      delete rest[key];
      set({ workOps: rest });
    },

    setWorkFormOpen(open) {
      set({ workFormOpen: open });
    },

    clearWorkFocus() {
      set({ workFocus: null });
    },

    webhooksChanged(webhooks, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      set({ ...(v === undefined ? {} : { version: v }), webhooks: webhooksByRepo(webhooks) });
    },

    spendChanged(spend, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      set({
        ...(v === undefined ? {} : { version: v }),
        spendViews: { ...state.spendViews, ...spendByWindow(spend) },
      });
    },

    runChatLoaded(runId, page, earlier = false) {
      const chats = get().runChats;
      set({ runChats: { ...chats, [runId]: chatFromPage(chats[runId], page, earlier) } });
    },

    runChatEvent(event, v) {
      const state = get();
      if (v !== undefined && state.version !== null && v <= state.version) return;
      // Every chat that shows a run of the event's session takes it; others are dropped (opening one loads its page).
      const runChats = { ...state.runChats };
      for (const [key, chat] of Object.entries(runChats)) {
        if (chatHasRun(chat, [event.run_id, ...event.run_ids])) runChats[key] = chatWithEvent(chat, event);
      }
      set({ ...(v === undefined ? {} : { version: v }), runChats });
    },

    runSendStarted(runId, send) {
      const chat = get().runChats[runId];
      if (chat) set({ runChats: { ...get().runChats, [runId]: chatWithSend(chat, send) } });
    },

    runSendStatus(runId, localId, status) {
      const chat = get().runChats[runId];
      if (chat) set({ runChats: { ...get().runChats, [runId]: chatWithSendStatus(chat, localId, status) } });
    },

    runSendFailed(runId, localId, reason) {
      // The server's failure names the run posted to; that may be a run of another page's key.
      const runChats = { ...get().runChats };
      for (const [key, chat] of Object.entries(runChats)) {
        if (key === runId || chatHasRun(chat, [runId])) runChats[key] = chatWithSendFailed(chat, localId, reason);
      }
      set({ runChats });
    },

    runSendErrorDismissed(runId) {
      const chat = get().runChats[runId];
      if (chat) set({ runChats: { ...get().runChats, [runId]: chatWithErrorDismissed(chat) } });
    },

    openRun(runId) {
      get().setView({ ...get().view, view: "agents", run: runId });
    },

    untrackedChanged(untracked, v) {
      const state = get();
      if (state.version !== null && v <= state.version) return;
      set({ version: v, untracked });
    },

    hello(v, ageSeconds, build) {
      const running = runningBuild();
      set({
        connection: "live",
        version: v,
        updatedAt: ageSeconds === null ? null : clock() - ageSeconds * 1000,
        // Once out of date a page stays so: only a reload fixes it.
        outOfDate: get().outOfDate || (build != null && running !== null && build !== running),
      });
    },

    setConnection(connection) {
      set({ connection });
    },

    setView(view) {
      set({ view });
    },

    focusRoot(root, view) {
      const current = get().view;
      get().setView({ ...current, root, ...(view ? { view } : {}) });
    },


    toggleFold(id) {
      const folded = get().folded;
      const next = folded.includes(id) ? folded.filter((key) => key !== id) : [...folded, id];
      preferences.saveFolded(next);
      set({ folded: next });
    },

    toggleSection(key) {
      const collapsed = get().collapsed;
      const next = collapsed.includes(key)
        ? collapsed.filter((k) => k !== key)
        : [...collapsed, key];
      preferences.saveCollapsed(next);
      set({ collapsed: next });
    },

    expandSection(key) {
      const collapsed = get().collapsed;
      if (!collapsed.includes(key)) return;
      const next = collapsed.filter((k) => k !== key);
      preferences.saveCollapsed(next);
      set({ collapsed: next });
    },
  }));
}
