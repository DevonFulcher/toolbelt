// What the transcript shows: entries grouped into display items, tool calls
// summarised on one line, long output clipped.
import type { ChatEntry, MetaEntry, PromptEntry, RunHeader, TextEntry, ThinkingEntry, ToolEntry } from "./types";

/** Tool calls in a row are folded under one line from this many on. */
export const TOOL_GROUP_MIN = 3;
/** Lines of a result shown before "Show all N lines". */
export const CLIP_LINES = 12;
/** A pause between two items at least this long gets a marker. */
export const GAP_SECONDS = 300;

export type Item =
  | { key: string; kind: "task"; entry: PromptEntry; gap: number }
  | { key: string; kind: "user"; entry: PromptEntry; gap: number }
  | { key: string; kind: "assistant"; entry: TextEntry; gap: number }
  | { key: string; kind: "thinking"; entry: ThinkingEntry; gap: number }
  /** Tool calls, and the thinking and system rows between them (in order). */
  | { key: string; kind: "tools"; entries: ChatEntry[]; gap: number }
  | { key: string; kind: "meta"; entries: MetaEntry[]; gap: number };

const seconds = (at: string | null): number | null => {
  if (at === null) return null;
  const ms = Date.parse(at);
  return Number.isNaN(ms) ? null : ms / 1000;
};

/** The tool calls among `entries`. */
export const callsOf = (entries: ChatEntry[]): ToolEntry[] => entries.filter((e): e is ToolEntry => e.kind === "tool");

/**
 * Entries (in index order) as display items. A prompt with origin "task" is the
 * task prompt. Tool calls form one item together with the thinking and system
 * rows between them; those rows after the last call are items of their own.
 */
export function buildItems(entries: ChatEntry[]): Item[] {
  const items: Item[] = [];
  let lastAt: number | null = null;
  // Thinking and system rows after a group's last call: they join it only if another call follows.
  let held: { entry: ChatEntry; gap: number }[] = [];
  const push = (entry: ChatEntry, gap: number): void => {
    const key = `e${entry.index}`;
    switch (entry.kind) {
      case "prompt":
        items.push(entry.origin === "task" ? { key, kind: "task", entry, gap } : { key, kind: "user", entry, gap });
        break;
      case "text":
        items.push({ key, kind: "assistant", entry, gap });
        break;
      case "thinking":
        items.push({ key, kind: "thinking", entry, gap });
        break;
      case "tool":
        items.push({ key, kind: "tools", entries: [entry], gap });
        break;
      default: {
        const last = items[items.length - 1];
        if (last?.kind === "meta") last.entries.push(entry);
        else items.push({ key, kind: "meta", entries: [entry], gap });
      }
    }
  };
  const release = (): void => {
    for (const { entry, gap } of held) push(entry, gap);
    held = [];
  };
  for (const entry of entries) {
    const at = seconds(entry.at);
    const gap = at !== null && lastAt !== null ? Math.max(0, at - lastAt) : 0;
    if (at !== null) lastAt = at;
    const last = items[items.length - 1];
    const open = last?.kind === "tools" && last.entries[0].sidechain === entry.sidechain;
    if (entry.kind === "tool" && open) {
      // Calls in a row join, unless one is a subagent's and the other is not.
      last.entries.push(...held.map((h) => h.entry), entry);
      held = [];
    } else if ((entry.kind === "thinking" || entry.kind === "system" || entry.kind === "other") && open) {
      held.push({ entry, gap });
    } else {
      release();
      push(entry, gap);
    }
  }
  release();
  return items;
}

/** The entries an item shows. */
export function itemEntries(item: Item): ChatEntry[] {
  return item.kind === "tools" || item.kind === "meta" ? item.entries : [item.entry];
}

/**
 * Where each ended turn's footer goes: after the last item that began before
 * the run ended (by item key). A turn with nothing before its end gets none.
 */
export function footersFor(items: Item[], runs: RunHeader[]): Map<string, RunHeader[]> {
  const footers = new Map<string, RunHeader[]>();
  const starts = items.map((item) => seconds(itemEntries(item)[0].at));
  for (const run of runs) {
    const end = run.ended_at === null ? null : seconds(run.ended_at);
    if (end === null) continue;
    let anchor = -1;
    starts.forEach((start, i) => {
      if (start !== null && start <= end + 1) anchor = i;
    });
    if (anchor < 0) continue;
    const key = items[anchor].key;
    footers.set(key, [...(footers.get(key) ?? []), run]);
  }
  return footers;
}

/** "12 min later", for a gap marker. */
export function gapLabel(gap: number): string {
  if (gap < 3600) return `${Math.round(gap / 60)} min later`;
  const hours = gap / 3600;
  return hours < 48 ? `${hours.toFixed(hours < 10 ? 1 : 0).replace(/\.0$/, "")} h later` : `${Math.round(hours / 24)} days later`;
}

const str = (value: unknown): string => (typeof value === "string" ? value : "");
const firstLine = (text: string): string => text.split("\n").find((line) => line.trim() !== "") ?? "";

/** The key argument of a tool call: the command, the file, the pattern. */
export function toolHeadline(name: string, input: Record<string, unknown>): string {
  switch (name) {
    case "Bash":
      return firstLine(str(input.command));
    case "Read":
    case "Edit":
    case "MultiEdit":
    case "Write":
    case "NotebookEdit":
      return str(input.file_path) || str(input.notebook_path);
    case "Grep":
    case "Glob": {
      const path = str(input.path);
      return path ? `${str(input.pattern)}  in ${path}` : str(input.pattern);
    }
    case "WebFetch":
      return str(input.url);
    case "WebSearch":
      return str(input.query);
    case "Task":
    case "Agent":
      return str(input.description);
    default: {
      const value = Object.values(input).find((v) => typeof v === "string" && v !== "");
      return typeof value === "string" ? firstLine(value) : "";
    }
  }
}

const plural = (n: number, one: string, many = `${one}s`): string => `${n} ${n === 1 ? one : many}`;

/** What a run of tool calls did, in a line: "ran 3 commands, read 2 files, edited 1 file · 1 failed". */
export function toolGroupSummary(tools: ToolEntry[]): string {
  const count = (names: string[]): number => tools.filter((t) => names.includes(t.name)).length;
  const known = ["Bash", "Read", "Edit", "MultiEdit", "Write", "NotebookEdit", "Grep", "Glob"];
  const parts: string[] = [];
  const bash = count(["Bash"]);
  if (bash) parts.push(`ran ${plural(bash, "command")}`);
  const read = count(["Read"]);
  if (read) parts.push(`read ${plural(read, "file")}`);
  const edited = count(["Edit", "MultiEdit", "NotebookEdit"]);
  if (edited) parts.push(`edited ${plural(edited, "file")}`);
  const written = count(["Write"]);
  if (written) parts.push(`wrote ${plural(written, "file")}`);
  const searched = count(["Grep", "Glob"]);
  if (searched) parts.push(`searched ${plural(searched, "time")}`);
  const others = new Map<string, number>();
  for (const tool of tools) if (!known.includes(tool.name)) others.set(tool.name, (others.get(tool.name) ?? 0) + 1);
  for (const [name, n] of others) parts.push(`${name} ×${n}`);
  const failed = tools.filter((t) => t.is_error).length;
  const pending = tools.filter((t) => t.pending).length;
  const tail = [failed ? `${failed} failed` : "", pending ? `${pending} running` : ""].filter(Boolean);
  return [parts.join(", "), ...tail].filter(Boolean).join(" · ");
}

export interface Clipped {
  text: string;
  total: number;
  clipped: boolean;
}

/** The first `max` lines of `text`, and how many there are in all. */
export function clipLines(text: string, max = CLIP_LINES): Clipped {
  const lines = text.split("\n");
  if (lines.length <= max) return { text, total: lines.length, clipped: false };
  return { text: lines.slice(0, max).join("\n"), total: lines.length, clipped: true };
}

/** The edits of an Edit / MultiEdit call, as before and after text. */
export function toolEdits(name: string, input: Record<string, unknown>): { before: string; after: string }[] | null {
  if (name === "Edit" && typeof input.old_string === "string" && typeof input.new_string === "string") {
    return [{ before: input.old_string, after: input.new_string }];
  }
  if (name === "MultiEdit" && Array.isArray(input.edits)) {
    return input.edits.map((edit) => ({ before: str((edit as Record<string, unknown>).old_string), after: str((edit as Record<string, unknown>).new_string) }));
  }
  return null;
}

/** A tool call in a line: the server's summary, else the key argument. */
export const toolLine = (tool: ToolEntry): string => tool.summary || toolHeadline(tool.name, tool.input);

export const prettyJson = (value: unknown): string => JSON.stringify(value, null, 2) ?? "null";

/** Whether `scroller` is at (or within `slack` px of) its bottom: new entries then keep it there. */
export function isNearBottom(m: { scrollTop: number; clientHeight: number; scrollHeight: number }, slack = 80): boolean {
  return m.scrollHeight - m.scrollTop - m.clientHeight <= slack;
}

/** A user's own text: the message's lines, for "Task prompt (N lines)". */
export const lineCount = (text: string): number => text.split("\n").length;
