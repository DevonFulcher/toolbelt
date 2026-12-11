import { describe, expect, test } from "vitest";
import { event, page, prompt, runHeader, said, tool } from "../../testing/runChatFixtures";
import { chatFromPage, chatWithEvent, chatWithSend, chatWithSendFailed, mergeEntries } from "./chatState";

const loaded = (entries = [prompt(0, "go"), said(1, "a")], parts = {}) => chatFromPage(undefined, page(entries, parts), false);

describe("run chat state", () => {
  test("an event replaces the entries from its index on, and a pending call is filled in", () => {
    const chat = chatFromPage(undefined, page([prompt(0, "go"), tool(1, "Bash", {}, null)], { running: true }), false);
    const next = chatWithEvent(chat, event([tool(1, "Bash", {}, "done"), said(2, "x")], { running: true }));
    expect(next.entries.map((e) => e.index)).toEqual([0, 1, 2]);
    expect(next.entries[1].kind === "tool" && next.entries[1].pending).toBe(false);
  });

  test("an event that would leave a gap is not applied: the chat is stale", () => {
    const next = chatWithEvent(loaded(), event([said(9, "far")]));
    expect(next.entries).toHaveLength(2);
    expect(next.stale).toBe(true);
  });

  test("a run that ends marks the chat to be read again, and a new run joins runs", () => {
    const chat = loaded([prompt(0, "go")], { running: true });
    const ended = chatWithEvent(chat, event([], { from_index: 1, running: false }));
    expect(ended.stale).toBe(true);
    const second = runHeader({ run_id: "r2", resumed_from: "r1" });
    expect(chatWithEvent(ended, event([prompt(1, "more", "user")], { running: true, run: second })).runs.map((r) => r.run_id)).toEqual(["r1", "r2"]);
  });

  test("the user's own prompt settles the pending send with the same text, once", () => {
    const sent = chatWithSend(loaded(), { localId: "l1", text: "more", status: "queued" });
    const twice = chatWithSend(sent, { localId: "l2", text: "more", status: "queued" });
    expect(chatWithEvent(twice, event([prompt(2, "more", "user")])).pending.map((p) => p.localId)).toEqual(["l2"]);
  });

  test("a failure removes the send and keeps its text", () => {
    const sent = chatWithSend(loaded(), { localId: "l1", text: "more", status: "posting" });
    const failed = chatWithSendFailed(sent, null, "no");
    expect(failed.pending).toEqual([]);
    expect(failed.sendError).toEqual({ reason: "no", text: "more" });
  });

  test("a tail that does not reach the loaded entries replaces them; earlier pages merge", () => {
    const chat = loaded([said(0, "a"), said(1, "b")]);
    const far = chatFromPage(chat, page([said(500, "z")], { has_earlier: true }), false);
    expect(far.entries.map((e) => e.index)).toEqual([500]);
    const earlier = chatFromPage(far, page([said(499, "y")], { has_earlier: false }), true);
    expect(earlier.entries.map((e) => e.index)).toEqual([499, 500]);
    expect(earlier.hasEarlier).toBe(false);
    expect(mergeEntries([], [])).toEqual([]);
  });
});
