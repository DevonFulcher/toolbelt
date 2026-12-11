// Writing work items from the Tasks tab: the draft a form edits, its checks, the
// request body a change needs, and how the page knows a request the server
// accepted (202) has taken effect. Pure: the store keeps the in-progress state
// and the live `work` event ends it.
import type { WorkItem, WorkKind } from "../api/generated";

/** What a form edits: one task. Ids of other tasks are plain strings; "" is none. */
export interface WorkDraft {
  title: string;
  description: string;
  notes: string;
  priority: number;
  kind: WorkKind;
  parent_id: string;
  external_ref: string;
  /** Ids of the tasks this one waits on (its `blocks` dependencies). */
  waits_on: string[];
}

export const EMPTY_DRAFT: WorkDraft = {
  title: "",
  description: "",
  notes: "",
  priority: 2,
  kind: "task",
  parent_id: "",
  external_ref: "",
  waits_on: [],
};

/** The tasks an item waits on. */
export function waitsOn(item: WorkItem): string[] {
  return item.depends_on.filter((dep) => dep.kind === "blocks").map((dep) => dep.id);
}

export function draftOf(item: WorkItem): WorkDraft {
  return {
    title: item.title,
    description: item.description,
    notes: item.notes,
    priority: item.priority,
    kind: item.kind,
    parent_id: item.parent_id ?? "",
    external_ref: item.external_ref ?? "",
    waits_on: waitsOn(item),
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
    notes: draft.notes,
    priority: draft.priority,
    kind: draft.kind,
    parent_id: draft.parent_id || null,
    external_ref: draft.external_ref.trim() || null,
    depends_on: draft.waits_on,
  };
}

export type WorkCreateBody = ReturnType<typeof createBody>;

export interface WorkPatchBody {
  title?: string;
  description?: string;
  notes?: string;
  priority?: number;
  kind?: WorkKind;
  parent_id?: string | null;
  external_ref?: string | null;
}

/** What changed from `item` to `draft`: the fields for the update request and,
 * when the tasks it waits on changed, the new list for the dependencies request. */
export function changesOf(item: WorkItem, draft: WorkDraft): { patch: WorkPatchBody; waitsOn: string[] | null } {
  const patch: WorkPatchBody = {};
  const title = draft.title.trim();
  if (title !== item.title) patch.title = title;
  if (draft.description !== item.description) patch.description = draft.description;
  if (draft.notes !== item.notes) patch.notes = draft.notes;
  if (draft.priority !== item.priority) patch.priority = draft.priority;
  if (draft.kind !== item.kind) patch.kind = draft.kind;
  if (draft.parent_id !== (item.parent_id ?? "")) patch.parent_id = draft.parent_id || null;
  const ref = draft.external_ref.trim();
  if (ref !== (item.external_ref ?? "")) patch.external_ref = ref || null;
  const before = waitsOn(item);
  const same = before.length === draft.waits_on.length && before.every((id) => draft.waits_on.includes(id));
  return { patch, waitsOn: same ? null : draft.waits_on };
}

export function hasChanges(changes: ReturnType<typeof changesOf>): boolean {
  return Object.keys(changes.patch).length > 0 || changes.waitsOn !== null;
}

export type WorkAction = "creating" | "saving" | "closing" | "reopening" | "deleting" | "commenting";

/** The word on a button while the action is out. */
export const WORK_ACTION_TEXT: Record<WorkAction, string> = {
  creating: "Creating…",
  saving: "Saving…",
  closing: "Closing…",
  reopening: "Reopening…",
  deleting: "Deleting…",
  commenting: "Posting…",
};

/** What the page saw when it sent the request, to tell when the server has acted. */
export interface WorkBase {
  /** Every id there was (for a create: the new one is the id not in it). */
  ids: string[];
  updated_at?: string;
  comment_count?: number;
  /** For a save that changes what the task waits on: the list it should end with. */
  waits_on?: string[];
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
    case "saving": {
      const touched = op.base.updated_at === undefined || item.updated_at !== op.base.updated_at;
      const wanted = op.base.waits_on;
      const waits = wanted === undefined || sameIds(waitsOn(item), wanted);
      return { done: touched && waits };
    }
  }
}

function sameIds(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((id) => b.includes(id));
}
