// The run chat's data: the server's own types (`GET /api/agents/runs/{id}/conversation`
// and the `run_conversation` event), and the page's state for one chat. Every
// entry keeps its `raw` source JSON, so nothing the harness provides is hidden.
import type {
  Conversation,
  ConversationEntry,
  OtherEntry,
  PromptEntry,
  RunConversationEvent,
  RunHeader,
  SystemEntry,
  TextEntry,
  ThinkingEntry,
  ToolEntry,
} from "../../api/generated";

export type { OtherEntry, PromptEntry, RunHeader, SystemEntry, TextEntry, ThinkingEntry, ToolEntry };
export type ChatEntry = ConversationEntry;
/** What the harness added around the conversation, or a row the server does not know. */
export type MetaEntry = SystemEntry | OtherEntry;
export type ConversationPage = Conversation;
export type ConversationEvent = RunConversationEvent;

/** A message of the user's that was sent from the chat and has not come back as an entry yet. */
export interface PendingSend {
  localId: string;
  text: string;
  /** "posting": the request is out; "queued": the server accepted it and the entry has not arrived. */
  status: "posting" | "queued";
}

/** One chat: a Claude session, every turn of it a run. */
export interface RunChat {
  /** Every run of the session, oldest first. */
  runs: RunHeader[];
  running: boolean;
  canMessage: boolean;
  /** Why a message cannot be sent now (null: it can). */
  cannotMessage: string | null;
  hasEarlier: boolean;
  entries: ChatEntry[];
  pending: PendingSend[];
  /** The last refused or failed send: its reason, and the text to put back in the composer. */
  sendError: { reason: string; text: string } | null;
  /** An event skipped entries the page lacks: the tail must be fetched again. */
  stale: boolean;
}

/** The latest turn: the run whose state the header shows. */
export const latestRun = (chat: RunChat): RunHeader => chat.runs[chat.runs.length - 1];
