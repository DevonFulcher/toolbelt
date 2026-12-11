// Writing work items from the Tasks tab: the draft a form edits, its checks, the
// request body a change needs, and how the page knows a request the server
// accepted (202) has taken effect. Pure: the store keeps the in-progress state
// and the live `work` event ends it.
import type { WorkItem } from "../api/generated";

/** What a form edits: one task. Ids of other tasks are plain strings; "" is none. */
export interface WorkDraft {
  title: string;
  description: string;
  priority: number;
  parent_id: string;
  /** Ids of the tasks this one depends on (its `blocks` dependencies). */
  depends_on: string[];
}

export const EMPTY_DRAFT: WorkDraft = {
  title: "",
  description: "",
  priority: 2,
  parent_id: "",
  depends_on: [],
};

/** The tasks an item depends on. */
export function dependsOn(item: WorkItem): string[] {
  return item.depends_on.filter((dep) => dep.kind === "blocks").map((dep) => dep.id);
}

export function draftOf(item: WorkItem): WorkDraft {
  return {
    title: item.title,
    description: item.description,
    priority: item.priority,
    parent_id: item.parent_id ?? "",
    depends_on: dependsOn(item),
  };
}

/** Why a draft cannot be sent, or null. */
export function draftProblem(draft: WorkDraft): string | null {
  if (!draft.title.trim()) return "A task needs a title.";
  return null;
}

/** The body of the create request. */
export function createBody(draft: WorkDraft) {
  return {
    title: draft.title.trim(),
    description: draft.description,
    priority: draft.priority,
    parent_id: draft.parent_id || null,
    depends_on: draft.depends_on,
  };
}

export type WorkCreateBody = ReturnType<typeof createBody>;

export interface WorkPatchBody {
  title?: string;
  description?: string;
  priority?: number;
  parent_id?: string | null;
}

/** What changed from `item` to `draft`: the fields for the update request and,
 * when the tasks it depends on changed, the new list for the dependencies request. */
export function changesOf(item: WorkItem, draft: WorkDraft): { patch: WorkPatchBody; dependsOn: string[] | null } {
  const patch: WorkPatchBody = {};
  const title = draft.title.trim();
  if (title !== item.title) patch.title = title;
  if (draft.description !== item.description) patch.description = draft.description;
  if (draft.priority !== item.priority) patch.priority = draft.priority;
  if (draft.parent_id !== (item.parent_id ?? "")) patch.parent_id = draft.parent_id || null;
  const before = dependsOn(item);
  const same = before.length === draft.depends_on.length && before.every((id) => draft.depends_on.includes(id));
  return { patch, dependsOn: same ? null : draft.depends_on };
}

export function hasChanges(changes: ReturnType<typeof changesOf>): boolean {
  return Object.keys(changes.patch).length > 0 || changes.dependsOn !== null;
}

export type WorkAction = "creating" | "saving" | "closing" | "reopening" | "deleting" | "commenting" | "chatting";

/** The word on a button while the action is out. */
export const WORK_ACTION_TEXT: Record<WorkAction, string> = {
  creating: "Creating…",
  saving: "Saving…",
  closing: "Closing…",
  reopening: "Reopening…",
  deleting: "Deleting…",
  commenting: "Posting…",
  chatting: "Starting…",
};

/** What the page saw when it sent the request, to tell when the server has acted. */
export interface WorkBase {
  /** Every id there was (for a create: the new one is the id not in it). */
  ids: string[];
  updated_at?: string;
  comment_count?: number;
  /** For starting a chat: how many chats the task had. */
  chats?: number;
  /** For a save that changes what the task depends on: the list it should end with. */
  depends_on?: string[];
}

/** The state of the request(s) on one task (key: its id; a create uses `NEW_WORK`). */
export interface WorkOp {
  /** What is in progress; null once it failed. */
  action: WorkAction | null;
  /** Why it failed (the server's reason), until dismissed. */
  error: string | null;
  base: WorkBase;
}

/** The key of the create request, which has no id yet. */
export const NEW_WORK = "new";

/** Did the server's list show the action done? `created` is the new id of a create. */
export function workOpDone(
  op: WorkOp,
  key: string,
  items: readonly WorkItem[],
): { done: boolean; created?: string } {
  if (op.action === null) return { done: false };
  if (op.action === "creating") {
    const known = new Set(op.base.ids);
    const created = items.find((item) => !known.has(item.id));
    return created ? { done: true, created: created.id } : { done: false };
  }
  const item = items.find((candidate) => candidate.id === key);
  // A task that is gone ends any action on it (and is what a delete is waiting for).
  if (!item) return { done: true };
  switch (op.action) {
    case "deleting":
      return { done: false };
    case "closing":
      return { done: item.status === "closed" };
    case "reopening":
      return { done: item.status === "open" };
    case "commenting":
      return { done: item.comment_count > (op.base.comment_count ?? 0) };
    case "chatting":
      return { done: item.chats.length > (op.base.chats ?? 0) };
    case "saving": {
      const touched = op.base.updated_at === undefined || item.updated_at !== op.base.updated_at;
      const wanted = op.base.depends_on;
      const waits = wanted === undefined || sameIds(dependsOn(item), wanted);
      return { done: touched && waits };
    }
  }
}

function sameIds(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((id) => b.includes(id));
}
