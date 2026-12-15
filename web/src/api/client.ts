import type { ConversationPage } from "../logic/runChat/types";
import type { WorkCreateBody, WorkPatchBody } from "../logic/workOps";
import type {
  Aggregate,
  EstimateBreakdown,
  DecisionAnswerInfo,
  DecisionInfo,
  DecisionList,
  AgentDefinitions,
  Agents,
  ProposalInfo,
  ProposalList,
  WorkItemDetail,
  WorkList,
  ProposalTag,
  SelfReview,
  MergeQueueInfo,
  ParkInfo,
  ParkRequest,
  ApproveAllRequest,
  ReviewComment,
  ReviewCommentCreate,
  ReviewCommentList,
  ReviewSubmitRequest,
  ReviewThreads,
  PersonalReviewState,
  FileApprovalRequest,
  Snapshot,
  SlackDraft,
  SlackPublishRequest,
  SlackDraftSelection,
  SlackSendRequest,
  SlackAccepted,
  ReviewChangedFile,
  ReviewDefinition,
  ReviewFile,
  ReviewFiles,
  ReviewSinceViewedList,
  ReviewViewedImport,
  ReviewViewedSet,
  ReviewViewedSetAll,
  ReviewViewedState,
  ReviewHover,
  Spend,
} from "./generated";

export const SNAPSHOT_URL = "/api/snapshot";
export const EVENTS_URL = "/api/events";

export async function fetchSnapshot(
  fetchImpl: typeof fetch = fetch,
): Promise<Snapshot> {
  const response = await fetchImpl(SNAPSHOT_URL, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${SNAPSHOT_URL}: HTTP ${response.status}`);
  return (await response.json()) as Snapshot;
}

export const AGGREGATE_URL = "/api/aggregate";

/** The aggregate view's numbers for the last `weeks` weeks, from the server's
 * background cache unless `refresh` asks GitHub for changes now. */
export async function fetchAggregate(
  weeks: number,
  repo: string,
  fetchImpl: typeof fetch = fetch,
  refresh = false,
): Promise<Aggregate> {
  const query = new URLSearchParams({ weeks: String(weeks) });
  if (repo) query.set("repo", repo);
  if (refresh) query.set("refresh", "true");
  const response = await fetchImpl(`${AGGREGATE_URL}?${query}`, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok)
    throw new Error(`${AGGREGATE_URL}: HTTP ${response.status}`);
  return (await response.json()) as Aggregate;
}

export const SPEND_URL = "/api/spend";

/** The spend view's data: windows of spend, and by-model and by-task tables
 * over the last `days` days. */
export async function fetchSpend(
  days: number,
  fetchImpl: typeof fetch = fetch,
): Promise<Spend> {
  const response = await fetchImpl(`${SPEND_URL}?days=${days}`, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${SPEND_URL}: HTTP ${response.status}`);
  return (await response.json()) as Spend;
}

export const WORK_URL = "/api/work";

/** Every work item, open and closed. */
export async function fetchWork(
  fetchImpl: typeof fetch = fetch,
): Promise<WorkList> {
  const response = await fetchImpl(WORK_URL, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${WORK_URL}: HTTP ${response.status}`);
  return (await response.json()) as WorkList;
}

/** One item with its comments. */
export async function fetchWorkItem(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<WorkItemDetail> {
  const url = `${WORK_URL}/${encodeURIComponent(id)}`;
  const response = await fetchImpl(url, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
  return (await response.json()) as WorkItemDetail;
}

// The writes below run in the background: each resolves once the server has
// accepted the request (202), the change arrives as the live `work` event, and a
// request that cannot start rejects with the server's reason.

/** Create a task. */
export async function createWork(
  body: WorkCreateBody,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(WORK_URL, body, fetchImpl);
}

/** Change fields of a task, or close or reopen it (`status`, with `close_reason`). */
export async function updateWork(
  id: string,
  body: WorkPatchBody & { status?: "open" | "closed"; close_reason?: string },
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await sendJson<unknown>(
    "PATCH",
    `${WORK_URL}/${encodeURIComponent(id)}`,
    body,
    fetchImpl,
  );
}

/** Replace the tasks `id` depends on. */
export async function setWorkDependencies(
  id: string,
  dependsOn: string[],
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await sendJson<unknown>(
    "PUT",
    `${WORK_URL}/${encodeURIComponent(id)}/dependencies`,
    { depends_on: dependsOn },
    fetchImpl,
  );
}

/** Delete a task with its dependency links and comments. */
export async function deleteWork(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await sendJson<unknown>(
    "DELETE",
    `${WORK_URL}/${encodeURIComponent(id)}`,
    undefined,
    fetchImpl,
  );
}

/** Add a comment to a task. */
export async function addWorkComment(
  id: string,
  body: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(
    `${WORK_URL}/${encodeURIComponent(id)}/comments`,
    { body },
    fetchImpl,
  );
}

/** Start an agent chat for a task in a new worktree of repo `repoId`; the chat shows up in the task's `chats`. */
export async function startWorkChat(
  id: string,
  repoId: number,
  text: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(
    `${WORK_URL}/${encodeURIComponent(id)}/chat`,
    { repo_id: repoId, text },
    fetchImpl,
  );
}

export const PROPOSALS_URL = "/api/proposals";

/** What the proposer has proposed, and what it is doing. */
export async function fetchProposals(
  fetchImpl: typeof fetch = fetch,
): Promise<ProposalList> {
  const response = await fetchImpl(PROPOSALS_URL, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok)
    throw new Error(`${PROPOSALS_URL}: HTTP ${response.status}`);
  return (await response.json()) as ProposalList;
}

/** Approve a proposal: a worker picks it up. Rejects with the server's reason. */
export function approveProposal(
  proposalId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<ProposalInfo> {
  return postJson<ProposalInfo>(
    `${PROPOSALS_URL}/approve`,
    { proposal_id: proposalId },
    fetchImpl,
  );
}

/** Reject a proposal, with an optional reason and tags the proposer learns from. */
export function rejectProposal(
  proposalId: string,
  reason: string,
  tags: ProposalTag[],
  fetchImpl: typeof fetch = fetch,
): Promise<ProposalInfo> {
  return postJson<ProposalInfo>(
    `${PROPOSALS_URL}/reject`,
    { proposal_id: proposalId, reason, tags },
    fetchImpl,
  );
}

/** Write a new version of the guidelines the proposer is given. */
export function writeProposalGuidelines(
  body: string,
  fetchImpl: typeof fetch = fetch,
): Promise<ProposalList> {
  return postJson<ProposalList>(
    `${PROPOSALS_URL}/guidelines`,
    { body },
    fetchImpl,
  );
}

export const SELF_URL = "/api/self";

/** The daily self-review: its findings and what the review is doing. */
export async function fetchSelfReview(
  fetchImpl: typeof fetch = fetch,
): Promise<SelfReview> {
  const response = await fetchImpl(SELF_URL, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${SELF_URL}: HTTP ${response.status}`);
  return (await response.json()) as SelfReview;
}

/** Start a review now. Answers once the run is recorded; rejects with the server's reason. */
export async function runSelfReview(
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(`${SELF_URL}/run`, {}, fetchImpl);
}

/** Start the act agent on a finding's recommendation. Answers once the run is recorded; rejects with the server's reason. */
export async function actOnFinding(
  findingId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(
    `${SELF_URL}/findings/${encodeURIComponent(findingId)}/act`,
    {},
    fetchImpl,
  );
}

export const AGENTS_URL = "/api/agents";

/** Entries fetched per page of a run's chat. */
export const CHAT_PAGE_SIZE = 200;

/** A page of a run's conversation: the latest entries, or those before index `before`. */
export async function fetchRunChat(
  runId: string,
  options: { before?: number; limit?: number } = {},
  fetchImpl: typeof fetch = fetch,
): Promise<ConversationPage> {
  const query = new URLSearchParams({
    limit: String(options.limit ?? CHAT_PAGE_SIZE),
  });
  if (options.before !== undefined) query.set("before", String(options.before));
  const url = `${AGENTS_URL}/runs/${encodeURIComponent(runId)}/conversation?${query}`;
  const response = await fetchImpl(url, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok)
    throw new Error(
      `${AGENTS_URL}/runs/${runId}/conversation: HTTP ${response.status}`,
    );
  return (await response.json()) as ConversationPage;
}

/** Send a message to a run: the next turn of its session. Answers 202; a refusal throws its reason. */
export async function sendRunMessage(
  runId: string,
  text: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(
    `${AGENTS_URL}/runs/${encodeURIComponent(runId)}/messages`,
    { text },
    fetchImpl,
  );
}

/** What the autonomous agents are doing, may do, and may not do and why. */
export async function fetchAgents(
  fetchImpl: typeof fetch = fetch,
): Promise<Agents> {
  const response = await fetchImpl(AGENTS_URL, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${AGENTS_URL}: HTTP ${response.status}`);
  return (await response.json()) as Agents;
}

/** Every kind of autonomous agent: what it does, may use, what starts it. */
export async function fetchAgentDefinitions(
  fetchImpl: typeof fetch = fetch,
): Promise<AgentDefinitions> {
  const url = `${AGENTS_URL}/definitions`;
  const response = await fetchImpl(url, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
  return (await response.json()) as AgentDefinitions;
}

/** Switch the autonomous agents on or off. */
export async function setAgentsEnabled(
  enabled: boolean,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  const response = await fetchImpl(`${AGENTS_URL}/enabled`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ enabled }),
  });
  if (!response.ok)
    throw new Error(`${AGENTS_URL}/enabled: HTTP ${response.status}`);
}

/** Let the agents start runs (or only decide, as in a dry run). */
export async function setAgentsLaunching(
  launching: boolean,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  const response = await fetchImpl(`${AGENTS_URL}/launching`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "application/json" },
    body: JSON.stringify({ launching }),
  });
  if (!response.ok)
    throw new Error(`${AGENTS_URL}/launching: HTTP ${response.status}`);
}

/** Stop a run that is working. */
export async function stopAgentRun(
  runId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  const response = await fetchImpl(
    `${AGENTS_URL}/runs/${encodeURIComponent(runId)}/stop`,
    {
      method: "POST",
      headers: { Accept: "application/json" },
    },
  );
  if (!response.ok)
    throw new Error(
      `${AGENTS_URL}/runs/${runId}/stop: HTTP ${response.status}`,
    );
}

/** Start a run on a task by hand; the error says which rule still stops it. */
/** Every model's answer for a task (the estimate popup). */
export async function fetchEstimateBreakdown(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<EstimateBreakdown> {
  const response = await fetchImpl(
    `/api/estimate?id=${encodeURIComponent(id)}`,
  );
  if (!response.ok) throw new Error(`estimate: ${response.status}`);
  return (await response.json()) as EstimateBreakdown;
}

export async function startAgentRun(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  const response = await fetchImpl(`${AGENTS_URL}/start`, {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ id }),
  });
  if (response.ok) return;
  const detail = (
    (await response.json().catch(() => ({}))) as { detail?: unknown }
  ).detail;
  throw new Error(
    typeof detail === "string"
      ? detail
      : `${AGENTS_URL}/start: HTTP ${response.status}`,
  );
}

/** Start a validate run on a task by hand (a review of its branch before any
 * PR); the error says which rule still stops it. */
export async function validateTask(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(`${AGENTS_URL}/validate`, { id }, fetchImpl);
}

/** Land a branch's PR (`toolbelt git merge`); resolves with what it did, and
 * rejects with the server's reason when the branch is not ready to merge. */
/** POST ``body`` as JSON to ``path``; an error response throws its ``detail``. */
async function postJson<T>(
  path: string,
  body: unknown,
  fetchImpl: typeof fetch,
): Promise<T> {
  return sendJson<T>("POST", path, body, fetchImpl);
}

/** The reason in an error body's ``detail``: a string, or a list of validation errors. */
function detailText(detail: unknown): string | null {
  if (typeof detail === "string") return detail;
  if (Array.isArray(detail)) {
    const messages = detail
      .map((entry) => (entry as { msg?: unknown })?.msg)
      .filter((msg) => typeof msg === "string");
    return messages.length > 0 ? messages.join("; ") : null;
  }
  return null;
}

/** ``body`` as JSON with ``method`` to ``path``; an error response throws its ``detail``. */
async function sendJson<T>(
  method: string,
  path: string,
  body: unknown,
  fetchImpl: typeof fetch,
): Promise<T> {
  const response = await fetchImpl(path, {
    method,
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!response.ok) {
    const detail = (
      (await response.json().catch(() => ({}))) as { detail?: unknown }
    ).detail;
    throw new Error(detailText(detail) ?? `${path}: HTTP ${response.status}`);
  }
  return (await response.json().catch(() => undefined)) as T;
}

/** The Slack messages toolbelt would post (or bump) for the branch's PR. `selection` is
 * every PR a post lists as the user left it (checked or not, which channel, who is asked
 * about it); omitted, the PRs of the branch's stack that are ready are checked and the
 * draft lists the others, unchecked. `reassign` drafts asking someone else to review the
 * PR, in the thread it was posted in. */
export function fetchSlackDraft(
  id: string,
  options: {
    assigneeId?: string | null;
    selection?: SlackDraftSelection[];
    reassign?: boolean;
  } = {},
  fetchImpl: typeof fetch = fetch,
): Promise<SlackDraft> {
  const body = {
    id,
    assignee_id: options.assigneeId ?? null,
    ...(options.selection === undefined
      ? {}
      : { selection: options.selection }),
    ...(options.reassign ? { reassign: true } : {}),
  };
  return postJson<SlackDraft>("/api/slack/draft", body, fetchImpl);
}

/** Post the confirmed message. It is posted in the background: this resolves once
 * the server has accepted it (the PRs then read `posting`), and rejects with the
 * server's reason when it cannot go. */
export function sendSlack(
  request: SlackSendRequest,
  fetchImpl: typeof fetch = fetch,
): Promise<SlackAccepted> {
  return postJson<SlackAccepted>("/api/slack/send", request, fetchImpl);
}

/** Compress a ready PR or mark a draft PR ready, then (unless ``post_in_slack`` is
 * false, which needs only the ``id``) post the confirmed Slack message. */
export function publishSlack(
  request: SlackPublishRequest,
  fetchImpl: typeof fetch = fetch,
): Promise<SlackAccepted> {
  return postJson<SlackAccepted>("/api/slack/publish", request, fetchImpl);
}

/** Merge the branch's PR as soon as its CI has passed; rejects with the server's
 * reason when it is not approved and waiting on nothing but CI. */
export function queueMerge(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<MergeQueueInfo> {
  return postJson<MergeQueueInfo>("/api/merge/queue", { id }, fetchImpl);
}

/** The questions agents asked about the branch's task, oldest first. */
export async function fetchDecisions(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<DecisionList> {
  const response = await fetchImpl(
    `/api/decisions?id=${encodeURIComponent(id)}`,
    {
      headers: { Accept: "application/json" },
    },
  );
  if (!response.ok) throw new Error(`/api/decisions: HTTP ${response.status}`);
  return (await response.json()) as DecisionList;
}

/** Answer a question: one answer per point (an option, words, or both). Rejects
 * with the server's reason when the answers do not fit or it was answered already. */
export function answerDecision(
  decisionId: string,
  answers: DecisionAnswerInfo[],
  fetchImpl: typeof fetch = fetch,
): Promise<DecisionInfo> {
  return postJson<DecisionInfo>(
    "/api/decisions/answer",
    { decision_id: decisionId, answers },
    fetchImpl,
  );
}

/** Delete a question (an orphaned one, or one that is no longer wanted). */
export function deleteDecision(
  decisionId: string,
  fetchImpl: typeof fetch = fetch,
): Promise<DecisionInfo> {
  return postJson<DecisionInfo>(
    "/api/decisions/delete",
    { decision_id: decisionId },
    fetchImpl,
  );
}

/** Look the branch's PR up again now. The server does it in the background: this
 * resolves once it has accepted the request, and the card's age moves when the
 * lookup arrives. */
export async function refreshBranch(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>("/api/refresh", { id }, fetchImpl);
}

/** Acknowledge the comments the branch's merged PR received (``prNumber`` finds the
 * card of a removed branch), so its card goes away. Quick: it resolves once the server has stored it; rejects with the
 * server's reason when the PR is not merged. */
export async function acknowledgeComments(
  id: string,
  prNumber: number | null,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  const response = await fetchImpl("/api/acknowledge", {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ id, pr_number: prNumber }),
  });
  if (!response.ok) {
    const detail = (
      (await response.json().catch(() => ({}))) as { detail?: unknown }
    ).detail;
    throw new Error(
      typeof detail === "string"
        ? detail
        : `/api/acknowledge: HTTP ${response.status}`,
    );
  }
}

/** Take the branch's PR off the merge queue. */
export async function unqueueMerge(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  const response = await fetchImpl("/api/merge/unqueue", {
    method: "POST",
    headers: { Accept: "application/json", "Content-Type": "application/json" },
    body: JSON.stringify({ id }),
  });
  if (!response.ok)
    throw new Error(`/api/merge/unqueue: HTTP ${response.status}`);
}

/** Merge the branch's PR. It is merged in the background: this resolves once the
 * server has accepted it (the PR then reads `merging`, and a failure is its merge
 * queue `notice`), and rejects with the server's reason when it is not ready. */
export async function mergeBranch(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>("/api/merge", { id }, fetchImpl);
}

/** Repoint the branch's stack parent (`toolbelt git set-parent`). It runs in the
 * background: this resolves once the server has accepted it (the card's parent
 * then reads `setting`, and a failure is its `notice`), and rejects with the
 * server's reason when it cannot start. */
export async function setParent(
  id: string,
  parent: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>("/api/set-parent", { id, parent }, fetchImpl);
}

/** Park the branch's task (see docs/parking.md). A quick write: this resolves with the park once it is stored (the card then reads Parked, through the live stream), and rejects with the server's reason when it cannot be parked. */
export async function parkBranch(
  request: ParkRequest,
  fetchImpl: typeof fetch = fetch,
): Promise<ParkInfo> {
  return postJson<ParkInfo>("/api/park", request, fetchImpl);
}

/** End the branch's park. */
export async function unparkBranch(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>("/api/unpark", { id }, fetchImpl);
}

/** Remove the branch, its worktree and its stack entry (`toolbelt git remove`).
 * It runs in the background: this resolves once the server has accepted it (the
 * card then reads `removing`, the branch leaves the page when it is done, and a
 * failure is the card's `notice`), and rejects with the server's reason when it
 * cannot start. */
export async function removeBranch(
  id: string,
  options: { force: boolean; reason: string },
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>("/api/remove-branch", { id, ...options }, fetchImpl);
}

/** Merge the base branch into the branch's stack and push
 * (`toolbelt git sync --merge-base-branch`). Runs on the server in the
 * background: this resolves once it is accepted (the card's `behind_base` says
 * when it ends and why it failed) and rejects with the server's reason when it
 * cannot start. */
export async function syncWithBase(
  id: string,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>("/api/sync-base", { id }, fetchImpl);
}

export const REVIEW_URL = "/api/review";

/** The revisions a review compares: `base...head` in one tracked repo. */
export interface ReviewRevisions {
  repo: number;
  base: string;
  head: string;
}

export type ReviewSide = "old" | "new";

/** A position in a file on one side of the review (0-indexed; UTF-16 characters). */
export interface ReviewPosition {
  side: ReviewSide;
  path: string;
  line: number;
  character: number;
}

async function reviewGet<T>(
  route: string,
  query: Record<string, string | number>,
  fetchImpl: typeof fetch,
  signal?: AbortSignal,
): Promise<T> {
  const params = new URLSearchParams(
    Object.entries(query).map(([key, value]) => [key, String(value)]),
  );
  const response = await fetchImpl(`${REVIEW_URL}/${route}?${params}`, {
    headers: { Accept: "application/json" },
    signal,
  });
  if (!response.ok) {
    // The server says why (an unknown revision, a language server that failed).
    const body = (await response.json().catch(() => null)) as {
      detail?: string;
    } | null;
    throw new Error(
      body?.detail ?? `${REVIEW_URL}/${route}: HTTP ${response.status}`,
    );
  }
  return (await response.json()) as T;
}

export const fetchReviewFiles = (
  revisions: ReviewRevisions,
  fetchImpl: typeof fetch = fetch,
) => reviewGet<ReviewFiles>("files", { ...revisions }, fetchImpl);

/** What changed in each viewed file since the commit it was viewed at, as of the review's ``head`` commit. */
export const fetchSinceViewed = (
  repo: number,
  base: string,
  head: string,
  viewed: { path: string; commit: string }[],
  fetchImpl: typeof fetch = fetch,
) =>
  postJson<ReviewSinceViewedList>(
    `${REVIEW_URL}/since-viewed`,
    { repo, base, head, viewed },
    fetchImpl,
  );

/** The branch's (``head``'s) Viewed marks, kept on the server. ``base`` is what the Review view compares it with: the server uses it to give the branch the marks an older page kept per repo. */
export const fetchViewedState = (
  repo: number,
  base: string,
  head: string,
  fetchImpl: typeof fetch = fetch,
) => reviewGet<ReviewViewedState>("viewed", { repo, base, head }, fetchImpl);

/** Tick or untick a file (the server decides the mark; rejects with its reason). */
export const putViewed = (
  body: ReviewViewedSet,
  fetchImpl: typeof fetch = fetch,
) => sendJson<void>("PUT", `${REVIEW_URL}/viewed`, body, fetchImpl);

/** Mark every file of the review Viewed; the ones already viewed keep their marks. */
export const putAllViewed = (
  body: ReviewViewedSetAll,
  fetchImpl: typeof fetch = fetch,
) => sendJson<void>("PUT", `${REVIEW_URL}/viewed/all`, body, fetchImpl);

/** Hand the server the marks this browser kept before they lived there. */
export const importViewed = (
  body: ReviewViewedImport,
  fetchImpl: typeof fetch = fetch,
) => postJson<void>(`${REVIEW_URL}/viewed/import`, body, fetchImpl);

export const fetchReviewFile = (
  revisions: ReviewRevisions,
  file: ReviewChangedFile,
  fetchImpl: typeof fetch = fetch,
  signal?: AbortSignal,
) =>
  reviewGet<ReviewFile>(
    "file",
    {
      ...revisions,
      status: file.status,
      path: file.path,
      ...(file.old_path === null ? {} : { old_path: file.old_path }),
    },
    fetchImpl,
    signal,
  );

export const fetchReviewText = (
  revisions: ReviewRevisions,
  side: ReviewSide,
  path: string,
  fetchImpl: typeof fetch = fetch,
) => reviewGet<string>("text", { ...revisions, side, path }, fetchImpl);

export const fetchReviewHover = (
  revisions: ReviewRevisions,
  position: ReviewPosition,
  fetchImpl: typeof fetch = fetch,
) => reviewGet<ReviewHover>("hover", { ...revisions, ...position }, fetchImpl);

export const fetchReviewDefinition = (
  revisions: ReviewRevisions,
  position: ReviewPosition,
  fetchImpl: typeof fetch = fetch,
) =>
  reviewGet<ReviewDefinition>(
    "definition",
    { ...revisions, ...position },
    fetchImpl,
  );

/** The personal review of the branch the Review view shows, when it awaits one
 * (`null` otherwise). */
export async function fetchPersonalReview(
  repo: number,
  head: string,
  fetchImpl: typeof fetch = fetch,
): Promise<PersonalReviewState | null> {
  const url = `${REVIEW_URL}/personal?repo=${repo}&head=${encodeURIComponent(head)}`;
  const response = await fetchImpl(url, {
    headers: { Accept: "application/json" },
  });
  if (!response.ok) throw new Error(`${url}: HTTP ${response.status}`);
  return (await response.json()) as PersonalReviewState | null;
}

/** Approve one file's diff (as the page showed it, by its hash), or request
 * changes to it with a note. Approving the last unapproved file opens the PR in
 * the background. Rejects with the server's reason, e.g. the file's diff changed
 * since the page loaded. */
export async function decideFile(
  request: FileApprovalRequest,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(`${REVIEW_URL}/file`, request, fetchImpl);
}

/** Approve every file's diff as the page showed it; the PR opens in the
 * background. */
export async function approveAllFiles(
  request: ApproveAllRequest,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(`${REVIEW_URL}/approve-all`, request, fetchImpl);
}

/** The branch the review comments are for: the commits the files list resolved to, and the
 * name the page shows (what the drafts are kept under). */
export interface ReviewBranch extends ReviewRevisions {
  branch: string;
}

/** The branch's comments, each with where it is on its way to an agent's answer, and where its review can go (the personal review, nowhere). */
export const fetchReviewComments = (
  revisions: ReviewBranch,
  fetchImpl: typeof fetch = fetch,
) => reviewGet<ReviewCommentList>("comments", { ...revisions }, fetchImpl);

/** The review threads already on the branch's PR (none without a PR). */
export const fetchReviewThreads = (
  repo: number,
  branch: string,
  fetchImpl: typeof fetch = fetch,
) => reviewGet<ReviewThreads>("threads", { repo, branch }, fetchImpl);

/** Add a comment, which the server sends to the branch's agent in the background (its progress
 * arrives as `review_comment` events); rejects with the server's reason (the file has no such lines, no text). */
export const addReviewComment = (
  body: ReviewCommentCreate,
  fetchImpl: typeof fetch = fetch,
) => postJson<ReviewComment>(`${REVIEW_URL}/comments`, body, fetchImpl);

/** Send a comment that failed to the agent again; resolves once the server accepted it. */
export async function sendReviewCommentAgain(
  id: number,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(`${REVIEW_URL}/comments/${id}/send`, {}, fetchImpl);
}

export async function deleteReviewComment(
  id: number,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await sendJson<unknown>(
    "DELETE",
    `${REVIEW_URL}/comments/${id}`,
    undefined,
    fetchImpl,
  );
}

/** Submit the branch's review (its drafts and a summary) with a verdict. It runs in the
 * background: this resolves once the server accepted it, and the outcome (posted, or why
 * not) arrives as a `review_submit` event. Rejects with the server's reason when it
 * cannot start (nothing to say, a review is already on its way). */
export async function submitReview(
  request: ReviewSubmitRequest,
  fetchImpl: typeof fetch = fetch,
): Promise<void> {
  await postJson<unknown>(`${REVIEW_URL}/submit`, request, fetchImpl);
}
