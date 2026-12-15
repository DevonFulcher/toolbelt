import { describe, expect, test } from "vitest";
import type { ReviewComment, ReviewThread } from "../api/generated";
import { groupByPath, inlineItems, lineLabel, offLine } from "./reviewComments";

const comment = (id: number, over: Partial<ReviewComment> = {}): ReviewComment => ({
  id,
  path: "a.py",
  old_path: null,
  side: "new",
  start_line: 3,
  end_line: 3,
  body: "Why?",
  state: "sending",
  reply: null,
  error: null,
  run_id: null,
  outdated: false,
  ...over,
});

const thread = (over: Partial<ReviewThread> = {}): ReviewThread => ({
  path: "a.py",
  line: 5,
  side: "new",
  resolved: false,
  outdated: false,
  comments: [{ author: "pat", body: "Hm" }],
  ...over,
});

describe("lineLabel", () => {
  test("says the line, the range, the old side and the file", () => {
    expect(lineLabel(comment(1))).toBe("line 3");
    expect(lineLabel(comment(1, { end_line: 5 }))).toBe("lines 3-5");
    expect(lineLabel(comment(1, { side: "old" }))).toBe("line 3 (old)");
    expect(lineLabel(comment(1, { side: "file", start_line: 0, end_line: 0 }))).toBe("file");
  });
});

describe("inline and off-line comments", () => {
  const all = [
    comment(1),
    comment(2, { side: "old", start_line: 1, end_line: 1 }),
    comment(3, { outdated: true }),
    comment(4, { side: "file", start_line: 0, end_line: 0 }),
  ];
  const threads = [thread(), thread({ side: "old", line: 2 }), thread({ line: null }), thread({ outdated: true })];

  test("an editor shows its side's comments and threads that are in place, by line", () => {
    const items = inlineItems(all, threads, "new");

    expect(items.map((i) => (i.kind === "comment" ? `comment ${i.comment.id}` : `thread ${i.thread.line}`))).toEqual(["comment 1", "thread 5"]);
    expect(inlineItems(all, threads, "old").map((i) => i.kind)).toEqual(["comment", "thread"]);
  });

  test("a file's comments, outdated ones and threads out of place are listed on the card instead", () => {
    const split = offLine(all, threads, false);
    expect(split.comments.map((c) => c.id)).toEqual([3, 4]);
    expect(split.threads.map((t) => t.line)).toEqual([null, 5]);

    // One editor in the unified layout: the old side has no lines to sit under.
    const unified = offLine(all, threads, true);
    expect(unified.comments.map((c) => c.id)).toEqual([2, 3, 4]);
    expect(unified.threads.map((t) => t.line)).toEqual([2, null, 5]);
  });
});

describe("groupByPath", () => {
  test("groups by file in the tree's order, and orders a file's drafts by line", () => {
    const groups = groupByPath(
      [comment(1, { path: "b.py" }), comment(2, { path: "a.py", start_line: 9, end_line: 9 }), comment(3, { path: "a.py" }), comment(4, { path: "gone.py" })],
      ["a.py", "b.py"],
    );

    expect(groups.map((g) => [g.path, g.comments.map((c) => c.id)])).toEqual([
      ["a.py", [3, 2]],
      ["b.py", [1]],
      ["gone.py", [4]],
    ]);
  });
});
