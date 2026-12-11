// A work item as the API sends it, for tests.
import type { WorkItem } from "../api/generated";

export function workItem(id: string, overrides: Partial<WorkItem> = {}): WorkItem {
  return {
    id,
    title: `Title of ${id}`,
    description: "",
    notes: "",
    status: "open",
    priority: 2,
    kind: "task",
    parent_id: null,
    external_ref: null,
    created_at: "2026-10-19T12:00:00Z",
    updated_at: "2026-10-20T11:00:00Z",
    closed_at: null,
    close_reason: null,
    created_by: "devon",
    depends_on: [],
    blocks: [],
    comment_count: 0,
    ready: true,
    blocked: false,
    claims: [],
    ...overrides,
  };
}
