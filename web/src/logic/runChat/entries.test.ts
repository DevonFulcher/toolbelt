import { describe, expect, test } from "vitest";
import { other, prompt, said, system, thought, tool } from "../../testing/runChatFixtures";
import { runHeader } from "../../testing/runChatFixtures";
import type { ToolEntry } from "./types";
import { buildItems, clipLines, footersFor, gapLabel, isNearBottom, toolEdits, toolGroupSummary, toolHeadline } from "./entries";

describe("buildItems", () => {
  test("the first prompt is the task prompt, later ones are the user's messages", () => {
    const items = buildItems([prompt(0, "Fix CI", "task"), said(1, "On it"), prompt(2, "thanks", "user")]);
    expect(items.map((i) => i.kind)).toEqual(["task", "assistant", "user"]);
  });

  test("a subagent's calls do not join the agent's own", () => {
    const side = tool(2, "Bash", {});
    side.sidechain = true;
    const items = buildItems([tool(1, "Bash", {}), side, tool(3, "Bash", {})]);
    expect(items.map((i) => i.kind === "tools" && i.entries.length)).toEqual([1, 1, 1]);
  });

  test("tool calls form one item with the thinking and system rows between them; an answer breaks the run", () => {
    const items = buildItems([
      tool(1, "Bash", { command: "ls" }), thought(2, "hm"), system(3, "budget_usd"), tool(4, "Read", { file_path: "a" }), thought(5, "so"), said(6, "done"),
    ]);
    expect(items.map((i) => i.kind)).toEqual(["tools", "thinking", "assistant"]);
    expect(items[0].kind === "tools" && items[0].entries.map((e) => e.index)).toEqual([1, 2, 3, 4]);
  });

  test("keys are stable as a group grows", () => {
    const a = buildItems([tool(1, "Bash", { command: "ls" })]);
    const b = buildItems([tool(1, "Bash", { command: "ls" }), tool(2, "Bash", { command: "ls" })]);
    expect(a[0].key).toBe(b[0].key);
  });

  test("a pause of five minutes or more is a gap", () => {
    const items = buildItems([said(0, "a", 0), said(1, "b", 1), said(2, "c", 20)]);
    expect(items.map((i) => i.gap)).toEqual([0, 60, 19 * 60]);
    expect(gapLabel(19 * 60)).toBe("19 min later");
    expect(gapLabel(5400)).toBe("1.5 h later");
  });

  test("system, result and other entries are meta rows", () => {
    const items = buildItems([system(0, "environment"), other(1), said(2, "x"), system(3, "ai_title")]);
    expect(items.map((i) => i.kind)).toEqual(["meta", "assistant", "meta"]);
    expect(items[0].kind === "meta" && items[0].entries).toHaveLength(2);
  });
});

describe("footersFor", () => {
  test("an ended turn's footer follows the last item that began before it ended", () => {
    const items = buildItems([prompt(0, "go", "task", 0), said(1, "a", 1), prompt(2, "more", "user", 10), said(3, "b", 11)]);
    const first = runHeader({ run_id: "a", ended_at: new Date(Date.parse("2026-10-13T16:50:00+00:00") + 2 * 60_000).toISOString() });
    const second = runHeader({ run_id: "b", ended_at: new Date(Date.parse("2026-10-13T16:50:00+00:00") + 12 * 60_000).toISOString() });
    const footers = footersFor(items, [first, second]);
    expect(footers.get("e1")?.map((r) => r.run_id)).toEqual(["a"]);
    expect(footers.get("e3")?.map((r) => r.run_id)).toEqual(["b"]);
  });
});

describe("tool calls", () => {
  test("the headline is the key argument", () => {
    expect(toolHeadline("Bash", { command: "git status\nmore" })).toBe("git status");
    expect(toolHeadline("Read", { file_path: "/a/b.py" })).toBe("/a/b.py");
    expect(toolHeadline("Edit", { file_path: "/a/b.py", old_string: "x" })).toBe("/a/b.py");
    expect(toolHeadline("Grep", { pattern: "foo", path: "src" })).toBe("foo  in src");
    expect(toolHeadline("Glob", { pattern: "**/*.ts" })).toBe("**/*.ts");
    expect(toolHeadline("Custom", { n: 1, q: "hello" })).toBe("hello");
  });

  test("a group summary says what the calls did, and what failed or still runs", () => {
    const tools: ToolEntry[] = [
      tool(1, "Bash", {}), tool(2, "Bash", {}), tool(3, "Read", {}), tool(4, "Edit", {}, "x", { is_error: true }), tool(5, "Mcp", {}, null),
    ];
    expect(toolGroupSummary(tools)).toBe("ran 2 commands, read 1 file, edited 1 file, Mcp ×1 · 1 failed · 1 running");
  });

  test("an edit is before and after", () => {
    expect(toolEdits("Edit", { old_string: "a", new_string: "b" })).toEqual([{ before: "a", after: "b" }]);
    expect(toolEdits("MultiEdit", { edits: [{ old_string: "a", new_string: "b" }] })).toEqual([{ before: "a", after: "b" }]);
    expect(toolEdits("Bash", {})).toBeNull();
  });
});

describe("clipLines", () => {
  test("keeps short text and clips long text to the first lines, reporting the total", () => {
    expect(clipLines("a\nb", 12)).toEqual({ text: "a\nb", total: 2, clipped: false });
    const long = Array.from({ length: 30 }, (_, i) => `l${i}`).join("\n");
    const clipped = clipLines(long, 12);
    expect(clipped.clipped).toBe(true);
    expect(clipped.total).toBe(30);
    expect(clipped.text.split("\n")).toHaveLength(12);
  });
});

describe("isNearBottom", () => {
  test("is true within the slack of the end", () => {
    expect(isNearBottom({ scrollTop: 920, clientHeight: 100, scrollHeight: 1000 })).toBe(true);
    expect(isNearBottom({ scrollTop: 500, clientHeight: 100, scrollHeight: 1000 })).toBe(false);
  });
});
