// A run's conversation inside the Runs dialog: the same rows as the chat page
// (messages, folded tool calls with clipped results), read-only, in a box that
// scrolls by itself and follows the end while the run is working.
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { buildItems, isNearBottom } from "../../logic/runChat/entries";
import { ItemView } from "./ChatEntries";
import { useRunChat } from "./useRunChat";
import "./runChat.css";

/** Items drawn at most; "Load earlier" draws more. */
const RENDER_ITEMS = 60;

export function RunTranscript({ runId, fetchImpl = fetch }: { runId: string; fetchImpl?: typeof fetch }) {
  const { chat, loadError, loadingEarlier, loadEarlier } = useRunChat(runId, fetchImpl);
  const [rendered, setRendered] = useState(RENDER_ITEMS);
  const items = useMemo(() => buildItems(chat?.entries ?? []), [chat?.entries]);
  const box = useRef<HTMLDivElement>(null);
  const stuck = useRef(true);
  const last = chat?.entries[chat.entries.length - 1];
  const signature = `${last?.index ?? -1}:${chat?.entries.length ?? 0}:${last?.kind === "tool" && last.pending ? "p" : ""}:${chat?.running ?? false}`;

  useLayoutEffect(() => {
    const el = box.current;
    if (el !== null && stuck.current) el.scrollTop = el.scrollHeight;
  }, [signature]);

  if (chat === undefined) {
    return loadError === null ? (
      <p className="run-transcript-note" role="status">
        Loading the conversation…
      </p>
    ) : (
      <p className="run-transcript-note error" role="alert">{`Could not load the conversation: ${loadError}`}</p>
    );
  }
  const shown = items.length > rendered ? items.slice(items.length - rendered) : items;
  const hidden = items.length - shown.length;
  return (
    <div
      ref={box}
      className="run-transcript"
      role="log"
      aria-label="Conversation"
      onScroll={(event) => {
        stuck.current = isNearBottom(event.currentTarget);
      }}
    >
      {(hidden > 0 || chat.hasEarlier) && (
        <div className="chat-earlier">
          <button
            type="button"
            disabled={loadingEarlier}
            onClick={() => {
              stuck.current = false;
              if (hidden > 0) setRendered((n) => n + RENDER_ITEMS);
              else void loadEarlier().then(() => setRendered((n) => n + RENDER_ITEMS));
            }}
          >
            {loadingEarlier ? "Loading…" : "Load earlier"}
          </button>
        </div>
      )}
      {loadError !== null && (
        <p className="error" role="alert">{`Could not load more: ${loadError}`}</p>
      )}
      {items.length === 0 && <p className="run-transcript-note">Waiting for the first message…</p>}
      {shown.map((item) => (
        <ItemView key={item.key} item={item} />
      ))}
      {chat.running && (
        <div className="chat-row left">
          <div className="chat-typing" role="status" aria-label="The agent is working">
            <span /> <span /> <span />
            <em>working…</em>
          </div>
        </div>
      )}
    </div>
  );
}
