// The chat's composer: Enter sends, Shift+Enter is a new line. While the run
// works it is off (a message continues the session after the run), and a
// refused send puts its text back with the reason under it.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import type { RunChat } from "../../logic/runChat/types";
import { useAppStore } from "../../store/StoreContext";
import { StopControl } from "./StopControl";

const MAX_HEIGHT = 200;

export function RunChatComposer({ runId, chat, onSend }: { runId: string; chat: RunChat; onSend: (text: string) => Promise<void> }) {
  const store = useAppStore();
  const [draft, setDraft] = useState("");
  const box = useRef<HTMLTextAreaElement>(null);
  const sending = chat.pending.some((send) => send.status === "posting");
  const working = chat.running;
  const blocked = !working && !chat.canMessage;
  const disabled = working || blocked || sending;

  // A refused send: the text is back in the box.
  const error = chat.sendError;
  useEffect(() => {
    if (error !== null) setDraft((current) => (current === "" ? error.text : current));
  }, [error]);

  // Focus the box when the page opens and when the run ends.
  useEffect(() => {
    if (!working && !blocked) box.current?.focus();
  }, [working, blocked]);

  useLayoutEffect(() => {
    const el = box.current;
    if (el === null) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, MAX_HEIGHT)}px`;
    el.style.overflowY = el.scrollHeight > MAX_HEIGHT ? "auto" : "hidden";
  }, [draft]);

  const submit = (): void => {
    const text = draft.trim();
    if (text === "" || disabled) return;
    setDraft("");
    void onSend(text);
  };

  const placeholder = working
    ? "The agent is working. Stop it to send a message"
    : blocked
      ? (chat.cannotMessage ?? "This chat cannot be continued.")
      : "Send a message. It continues this session.";

  return (
    <form
      className="chat-composer"
      aria-label="Message the agent"
      onSubmit={(event) => {
        event.preventDefault();
        submit();
      }}
    >
      {error && (
        <div className="chat-send-error error" role="alert">
          {`Not sent: ${error.reason}`}
          <button type="button" className="chat-link" onClick={() => store.getState().runSendErrorDismissed(runId)}>
            Dismiss
          </button>
        </div>
      )}
      <div className="chat-composer-row">
        <textarea
          ref={box}
          aria-label="Message"
          rows={1}
          value={draft}
          placeholder={placeholder}
          disabled={working || blocked}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key !== "Enter" || event.nativeEvent.isComposing) return;
            if (event.shiftKey && !event.metaKey && !event.ctrlKey) return;
            event.preventDefault();
            submit();
          }}
        />
        {working ? (
          <StopControl runId={runId} />
        ) : (
          <button type="submit" className="chat-send" disabled={disabled || draft.trim() === ""}>
            {sending ? "Sending…" : "Send"}
          </button>
        )}
      </div>
    </form>
  );
}
