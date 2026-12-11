import { describe, expect, test } from "vitest";
import type { WorkItem } from "../api/generated";
import { workItem } from "../testing/workFixtures";
import { DEFAULT_WORK_FILTERS, workCounts, workLayout, workStateOf, type WorkFilters } from "./workLayout";

const filters = (overrides: Partial<WorkFilters> = {}): WorkFilters => ({ ...DEFAULT_WORK_FILTERS, ...overrides });
const shape = (items: WorkItem[], f = filters()) => workLayout(items, f).map((e) => [e.id, e.depth, e.context]);

describe("workLayout", () => {
  test("orders by priority, then by numeric id", () => {
    const items = [workItem("w-10", { priority: 1 }), workItem("w-2", { priority: 1 }), workItem("w-1", { priority: 3 }), workItem("w-3", { priority: 0 })];
    expect(shape(items).map(([id]) => id)).toEqual(["w-3", "w-2", "w-10", "w-1"]);
  });

  test("indents children under their parent, ordered the same way", () => {
    const items = [
      workItem("w-1", { kind: "epic", priority: 1 }),
      workItem("w-2", { parent_id: "w-1", priority: 3 }),
      workItem("w-3", { parent_id: "w-1", priority: 0 }),
      workItem("w-4", { parent_id: "w-3" }),
      workItem("w-5", { priority: 2 }),
    ];
    expect(shape(items)).toEqual([
      ["w-1", 0, false],
      ["w-3", 1, false],
      ["w-4", 2, false],
      ["w-2", 1, false],
      ["w-5", 0, false],
    ]);
  });

  test("shows only open items by default, closed ones when asked", () => {
    const items = [workItem("w-1"), workItem("w-2", { status: "closed", ready: false })];
    expect(shape(items).map(([id]) => id)).toEqual(["w-1"]);
    expect(shape(items, filters({ status: "closed" })).map(([id]) => id)).toEqual(["w-2"]);
    expect(shape(items, filters({ status: "all" })).map(([id]) => id)).toEqual(["w-1", "w-2"]);
  });

  test("a closed parent stays as a stub above its open children", () => {
    const items = [
      workItem("w-1", { kind: "epic", status: "closed", ready: false }),
      workItem("w-2", { parent_id: "w-1" }),
      workItem("w-3", { parent_id: "w-1" }),
    ];
    expect(shape(items)).toEqual([
      ["w-1", 0, true],
      ["w-2", 1, false],
      ["w-3", 1, false],
    ]);
  });

  test("a parent the filters leave out is a stub, and a subtree with nothing shown is dropped", () => {
    const items = [
      workItem("w-1", { priority: 4 }),
      workItem("w-2", { parent_id: "w-1", priority: 1 }),
      workItem("w-3", { priority: 4 }),
    ];
    expect(shape(items, filters({ priority: "1" }))).toEqual([
      ["w-1", 0, true],
      ["w-2", 1, false],
    ]);
  });

  test("an item whose parent does not exist, or a parent cycle, does not hang or vanish", () => {
    const items = [workItem("w-1", { parent_id: "w-9" }), workItem("w-2", { parent_id: "w-3" }), workItem("w-3", { parent_id: "w-2" })];
    expect(shape(items).map(([id]) => id)).toEqual(["w-1"]);
  });

  test("filters by kind, state and text", () => {
    const items = [
      workItem("w-1", { kind: "bug", title: "Crash on login", external_ref: "ABC-9" }),
      workItem("w-2", { ready: false, blocked: true, depends_on: [{ id: "w-1", kind: "blocks" }] }),
      workItem("w-3", { claims: [{ holder: "agent-1", kind: "agent", state: "working", link: null }] }),
    ];
    const ids = (f: Partial<WorkFilters>) => shape(items, filters(f)).map(([id]) => id);
    expect(ids({ kind: "bug" })).toEqual(["w-1"]);
    expect(ids({ state: "blocked" })).toEqual(["w-2"]);
    expect(ids({ state: "in_progress" })).toEqual(["w-3"]);
    expect(ids({ state: "ready" })).toEqual(["w-1"]);
    expect(ids({ q: "abc-9" })).toEqual(["w-1"]);
    expect(ids({ q: "w-3" })).toEqual(["w-3"]);
  });

  test("counts what the filters show", () => {
    const items = [workItem("w-1"), workItem("w-2", { status: "closed" })];
    expect(workCounts(items, filters())).toEqual({ shown: 1, total: 2 });
  });
});

describe("workStateOf", () => {
  test("a claim means in progress, ahead of blocked and ready; closed wins over everything", () => {
    const claim = { holder: "me", kind: "human" as const, state: "idle" as const, link: null };
    expect(workStateOf(workItem("w-1"))).toBe("ready");
    expect(workStateOf(workItem("w-1", { ready: false, blocked: true }))).toBe("blocked");
    expect(workStateOf(workItem("w-1", { claims: [claim] }))).toBe("in_progress");
    expect(workStateOf(workItem("w-1", { status: "closed", ready: false }))).toBe("closed");
  });
});
