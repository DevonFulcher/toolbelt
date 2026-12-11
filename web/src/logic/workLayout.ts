// The Tasks view's layout: which work items are shown, in what order, and how
// the parent/child hierarchy is indented. Pure: the same `Entry` shape as the
// Branches view's layout, so `railGuides` draws the rails.
import type { WorkItem } from "../api/generated";

export const WORK_STATUSES = ["open", "closed", "all"] as const;
export type WorkStatus = (typeof WORK_STATUSES)[number];
export const WORK_STATES = ["ready", "blocked", "in_progress"] as const;
export type WorkState = (typeof WORK_STATES)[number];
export const WORK_KINDS = ["task", "bug", "feature", "chore", "epic"] as const;
export const WORK_PRIORITIES = [0, 1, 2, 3, 4] as const;

export interface WorkFilters {
  /** Default "open". */
  status: WorkStatus;
  /** "" (any) or "0".."4". */
  priority: string;
  kind: string;
  state: string;
  q: string;
}

export const DEFAULT_WORK_FILTERS: WorkFilters = { status: "open", priority: "", kind: "", state: "", q: "" };

export interface WorkEntry {
  id: string;
  depth: number;
  /** Not a card: left out by the filters, or a closed parent. Drawn as a slim stub. */
  context: boolean;
}

/** The state of an item: what the state pill says and the State filter matches. */
export function workStateOf(item: WorkItem): WorkState | "closed" | null {
  if (item.status === "closed") return "closed";
  if (item.claims.length > 0) return "in_progress";
  if (item.blocked) return "blocked";
  if (item.ready) return "ready";
  return null;
}

function matches(item: WorkItem, filters: WorkFilters): boolean {
  if (filters.status !== "all" && item.status !== filters.status) return false;
  if (filters.priority !== "" && String(item.priority) !== filters.priority) return false;
  if (filters.kind && item.kind !== filters.kind) return false;
  if (filters.state && workStateOf(item) !== filters.state) return false;
  const q = filters.q.trim().toLowerCase();
  if (q) {
    const text = [item.id, item.title, item.description, item.external_ref ?? ""].join("\n").toLowerCase();
    if (!text.includes(q)) return false;
  }
  return true;
}

const byPriorityThenId = (a: WorkItem, b: WorkItem): number =>
  a.priority - b.priority || a.id.localeCompare(b.id, undefined, { numeric: true });

/**
 * Depth-first entries: each shown item under its parent (indented by depth),
 * siblings by priority then id. A shown item whose parent is not shown (closed,
 * or filtered out) gets the parent as a stub above it, so the hierarchy stays
 * whole; a stub is shown once, however many of its children are.
 */
export function workLayout(items: readonly WorkItem[], filters: WorkFilters): WorkEntry[] {
  const byId = new Map(items.map((item) => [item.id, item]));
  const shown = new Set(items.filter((item) => matches(item, filters)).map((item) => item.id));
  const childrenOf = new Map<string, WorkItem[]>();
  const add = (parent: string, item: WorkItem) => childrenOf.set(parent, [...(childrenOf.get(parent) ?? []), item]);
  // Every item keeps one place: under its parent when the parent exists, else at the top.
  const roots: WorkItem[] = [];
  for (const item of items) {
    if (item.parent_id && byId.has(item.parent_id)) add(item.parent_id, item);
    else roots.push(item);
  }
  // A subtree has something to show when any of its items is shown.
  const hasShown = new Map<string, boolean>();
  const subtreeShown = (item: WorkItem): boolean => {
    let found = hasShown.get(item.id);
    if (found === undefined) {
      hasShown.set(item.id, false); // guards a parent cycle
      found = shown.has(item.id) || (childrenOf.get(item.id) ?? []).some(subtreeShown);
      hasShown.set(item.id, found);
    }
    return found;
  };
  const out: WorkEntry[] = [];
  const visited = new Set<string>();
  const walk = (item: WorkItem, depth: number): void => {
    if (visited.has(item.id) || !subtreeShown(item)) return;
    visited.add(item.id);
    out.push({ id: item.id, depth, context: !shown.has(item.id) });
    for (const child of [...(childrenOf.get(item.id) ?? [])].sort(byPriorityThenId)) walk(child, depth + 1);
  };
  for (const root of [...roots].sort(byPriorityThenId)) walk(root, 0);
  return out;
}

/** How many items each filter would show, for the "n of m" count. */
export function workCounts(items: readonly WorkItem[], filters: WorkFilters): { shown: number; total: number } {
  return { shown: items.filter((item) => matches(item, filters)).length, total: items.length };
}
