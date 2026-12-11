// Pure updates of one run's chat (the store calls these).
import type { ChatEntry, ConversationEvent, ConversationPage, PendingSend, RunChat, RunHeader } from "./types";

/** `incoming` entries replace those with the same index; the result is in index order. */
export function mergeEntries(existing: ChatEntry[], incoming: ChatEntry[]): ChatEntry[] {
  if (incoming.length === 0) return existing;
  const byIndex = new Map<number, ChatEntry>();
  for (const entry of existing) byIndex.set(entry.index, entry);
  for (const entry of incoming) byIndex.set(entry.index, entry);
  return [...byIndex.values()].sort((a, b) => a.index - b.index);
}

/** The pending sends whose text now appears as a user prompt among `entries`: one send per entry. */
function settle(pending: PendingSend[], entries: ChatEntry[]): PendingSend[] {
  let rest = pending;
  for (const entry of entries) {
    if (entry.kind !== "prompt" || entry.origin !== "user") continue;
    const at = rest.findIndex((send) => send.text.trim() === entry.text.trim());
    if (at >= 0) rest = rest.filter((_, i) => i !== at);
  }
  return rest;
}

const lastIndex = (entries: ChatEntry[]): number => (entries.length === 0 ? -1 : entries[entries.length - 1].index);

/** `runs` with `run` put in place of the one with its id (or added at the end). */
function withRun(runs: RunHeader[], run: RunHeader): RunHeader[] {
  return runs.some((r) => r.run_id === run.run_id) ? runs.map((r) => (r.run_id === run.run_id ? run : r)) : [...runs, run];
}

/** A fetched page. `earlier`: the page before the loaded entries. */
export function chatFromPage(previous: RunChat | undefined, page: ConversationPage, earlier: boolean): RunChat {
  const had = previous?.entries ?? [];
  // A tail that does not reach the loaded entries (a long gap) replaces them.
  const gap = !earlier && had.length > 0 && page.entries.length > 0 && page.entries[0].index > lastIndex(had) + 1;
  const entries = gap || previous === undefined ? page.entries : mergeEntries(had, page.entries);
  const hasEarlier = earlier || gap || previous === undefined || had.length === 0 ? page.has_earlier : previous.hasEarlier;
  return {
    runs: page.runs,
    running: page.running,
    canMessage: page.can_message,
    cannotMessage: page.cannot_message,
    hasEarlier,
    entries,
    pending: settle(previous?.pending ?? [], page.entries),
    sendError: previous?.sendError ?? null,
    stale: false,
  };
}

/** Whether `chat` shows the session of a run (by any of its runs). */
export const chatHasRun = (chat: RunChat, runIds: string[]): boolean => chat.runs.some((run) => runIds.includes(run.run_id));

/**
 * The entries of an event replace the chat's from `from_index` on. Entries that
 * would leave a gap (events missed) are not applied: the chat is marked stale.
 */
export function chatWithEvent(previous: RunChat, event: ConversationEvent): RunChat {
  const runs = withRun(previous.runs, event.run);
  // A run that just ended: whether the chat can be continued now is the page's to say.
  const ended = previous.running && !event.running;
  const base = { ...previous, runs, running: event.running, stale: previous.stale || ended };
  if (event.from_index > lastIndex(previous.entries) + 1) return { ...base, stale: true };
  const kept = previous.entries.filter((entry) => entry.index < event.from_index);
  return {
    ...base,
    canMessage: event.running ? false : previous.canMessage,
    entries: [...kept, ...event.entries],
    pending: settle(previous.pending, event.entries),
  };
}

export function chatWithSend(previous: RunChat, send: PendingSend): RunChat {
  return { ...previous, pending: [...previous.pending, send], sendError: null };
}

export function chatWithSendStatus(previous: RunChat, localId: string, status: PendingSend["status"]): RunChat {
  return { ...previous, pending: previous.pending.map((send) => (send.localId === localId ? { ...send, status } : send)) };
}

/** A send failed: the oldest pending one when `localId` is not known (the failure event names only the run). */
export function chatWithSendFailed(previous: RunChat, localId: string | null, reason: string): RunChat {
  const failed = previous.pending.find((send) => send.localId === localId) ?? previous.pending[0];
  return {
    ...previous,
    pending: previous.pending.filter((send) => send !== failed),
    sendError: { reason, text: failed?.text ?? "" },
  };
}

export function chatWithErrorDismissed(previous: RunChat): RunChat {
  return { ...previous, sendError: null };
}
