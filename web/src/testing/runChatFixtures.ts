// Small run chat payloads for the tests.
import type { ChatEntry, ConversationEvent, ConversationPage, OtherEntry, RunHeader, SystemEntry, ToolEntry } from "../logic/runChat/types";

export function runHeader(parts: Partial<RunHeader> = {}): RunHeader {
  return {
    run_id: "r1",
    id: "1:devon/c",
    repo: "api",
    branch: "devon/c",
    job: "resolve_comments",
    resumed_from: null,
    model: "claude-haiku-5-5",
    state: "succeeded",
    started_at: "2026-10-13T16:50:00+00:00",
    ended_at: "2026-10-13T16:55:00+00:00",
    duration_seconds: 300,
    cost_usd: 0.0831,
    turns: 9,
    tokens: { input: 1000, output: 500, cache_read: 0, cache_creation: 0 },
    session_id: "sess-1",
    worktree: "/work/devon-c",
    pr_url: "https://github.com/acme/api/pull/7",
    claim: null,
    stop_reason: null,
    summary: "Replied to **two** threads.",
    error: null,
    activity: null,
    work_item_id: null,
    ...parts,
  };
}

const at = (minutes: number): string => new Date(Date.parse("2026-10-13T16:50:00+00:00") + minutes * 60_000).toISOString();
const base = (index: number, minutes: number, raw: unknown) => ({ index, at: at(minutes), raw, uuid: null, sidechain: false });
const assistant = { message_id: null, model: null, usage: null, stop_reason: null };

export const prompt = (index: number, text: string, origin: "task" | "answer" | "user" | "subagent" = "task", minutes = index): ChatEntry => ({
  kind: "prompt", ...base(index, minutes, { text }), text, text_length: text.length, origin, images: 0,
});
export const said = (index: number, text: string, minutes = index): ChatEntry => ({
  kind: "text", ...base(index, minutes, { text }), ...assistant, text, text_length: text.length,
});
export const thought = (index: number, text: string, minutes = index): ChatEntry => ({
  kind: "thinking", ...base(index, minutes, { text }), ...assistant, text, text_length: text.length, redacted: false,
});
export function tool(index: number, name: string, input: Record<string, unknown>, result: string | null = "ok", extra: Partial<ToolEntry> = {}, minutes = index): ToolEntry {
  return {
    kind: "tool", ...base(index, minutes, { use: { name, input } }), ...assistant, tool_use_id: `t${index}`, name, input,
    summary: "", detail: null, result, result_length: result?.length ?? 0, result_images: 0, result_at: null,
    is_error: false, pending: result === null, ...extra,
  };
}
export const system = (index: number, subtype: string, data: unknown = {}, minutes = index): SystemEntry => ({
  kind: "system", ...base(index, minutes, undefined), subtype, data,
});
export const other = (index: number, raw: unknown = {}, minutes = index): OtherEntry => ({ kind: "other", ...base(index, minutes, raw), row_type: "weird" });

export function page(entries: ChatEntry[], parts: Partial<ConversationPage> = {}): ConversationPage {
  const run = parts.run ?? runHeader();
  return {
    run, runs: [run], session_id: "sess-1", running: false, can_message: true, cannot_message: null,
    total: entries.length, has_earlier: false, entries, ...parts,
  };
}

export function event(entries: ChatEntry[], parts: Partial<ConversationEvent> = {}): ConversationEvent {
  const run = parts.run ?? runHeader();
  return {
    run_id: run.run_id, run_ids: [run.run_id], session_id: "sess-1", from_index: entries[0]?.index ?? 0, entries,
    total: 0, running: false, run, type: "run_conversation", v: 1, ...parts,
  };
}
