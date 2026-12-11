import { describe, expect, test } from "vitest";
import { workItem } from "../testing/workFixtures";
import { EMPTY_DRAFT, changesOf, createBody, draftOf, draftProblem, hasChanges, workOpDone, type WorkOp } from "./workOps";

const op = (action: WorkOp["action"], base: Partial<WorkOp["base"]> = {}): WorkOp => ({ action, error: null, base: { ids: ["w-1"], ...base } });

describe("a draft", () => {
  test("needs a title that is not blank", () => {
    expect(draftProblem(EMPTY_DRAFT)).toBe("A task needs a title.");
    expect(draftProblem({ ...EMPTY_DRAFT, title: "   " })).not.toBeNull();
    expect(draftProblem({ ...EMPTY_DRAFT, title: "x" })).toBeNull();
  });

  test("makes the create body with nulls for an empty parent and reference", () => {
    expect(createBody({ ...EMPTY_DRAFT, title: " Do it ", waits_on: ["w-2"] })).toEqual({
      title: "Do it",
      description: "",
      notes: "",
      priority: 2,
      kind: "task",
      parent_id: null,
      external_ref: null,
      depends_on: ["w-2"],
    });
  });

  test("changesOf lists only what changed, and the waits-on list only when it did", () => {
    const item = workItem("w-1", { depends_on: [{ id: "w-2", kind: "blocks" }], external_ref: "A-1" });
    expect(hasChanges(changesOf(item, draftOf(item)))).toBe(false);
    const changed = changesOf(item, { ...draftOf(item), title: "New", parent_id: "w-9", external_ref: "", waits_on: [] });
    expect(changed).toEqual({ patch: { title: "New", parent_id: "w-9", external_ref: null }, waitsOn: [] });
  });
});

describe("workOpDone", () => {
  const items = [workItem("w-1", { updated_at: "2026-10-21T00:00:00Z", comment_count: 1 })];

  test("a create is done when an item the page did not know appears", () => {
    expect(workOpDone(op("creating"), "new", items)).toEqual({ done: false });
    expect(workOpDone(op("creating"), "new", [...items, workItem("w-2")])).toEqual({ done: true, created: "w-2" });
  });

  test("a save is done when updated_at moved and the waits-on list is as wanted", () => {
    expect(workOpDone(op("saving", { updated_at: "2026-10-21T00:00:00Z" }), "w-1", items).done).toBe(false);
    expect(workOpDone(op("saving", { updated_at: "old" }), "w-1", items).done).toBe(true);
    expect(workOpDone(op("saving", { waits_on: ["w-3"] }), "w-1", items).done).toBe(false);
  });

  test("close, reopen, comment and delete", () => {
    expect(workOpDone(op("closing"), "w-1", items).done).toBe(false);
    expect(workOpDone(op("closing"), "w-1", [workItem("w-1", { status: "closed" })]).done).toBe(true);
    expect(workOpDone(op("reopening"), "w-1", items).done).toBe(true);
    expect(workOpDone(op("commenting", { comment_count: 1 }), "w-1", items).done).toBe(false);
    expect(workOpDone(op("commenting", { comment_count: 0 }), "w-1", items).done).toBe(true);
    expect(workOpDone(op("deleting"), "w-1", items).done).toBe(false);
    expect(workOpDone(op("deleting"), "w-1", [])).toEqual({ done: true });
  });

  test("a failed op is never done", () => {
    expect(workOpDone({ action: null, error: "no", base: { ids: [] } }, "w-1", [])).toEqual({ done: false });
  });
});
