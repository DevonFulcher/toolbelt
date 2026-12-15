// The comment pieces of the review view: the form that writes one, a comment
// sent to an agent (its status and answer), and a thread already on the PR. They render both inside the
// diff editors (under a line, see reviewCommentWidgets) and in the card's own
// list (comments on a file, outdated ones).
import { useEffect, useRef, useState } from "react";
import type { ReviewComment, ReviewThread } from "../api/generated";
import { lineLabel } from "../logic/reviewComments";
import { ChatLink } from "./AgentsView";
import { Markdown } from "./runChat/Markdown";

/** What a new comment is on. */
export interface NewComment {
  path: string;
  old_path: string | null;
  side: ReviewComment["side"];
  start_line: number;
  end_line: number;
  body: string;
}

/** What the diff does to the comments; each rejects with the server's reason. */
export interface CommentActions {
  /** Records the comment; the server sends it to the agent in the background. */
  add(comment: NewComment): Promise<void>;
  /** Sends a comment that failed again. */
  sendAgain(id: number): Promise<void>;
  /** Dismisses a comment. */
  remove(id: number): Promise<void>;
}

export const messageOf = (error: unknown): string =>
  error instanceof Error ? error.message : String(error);

/** A box to write a comment in. Cmd/Ctrl-Enter saves, Escape cancels. */
export function CommentForm({
  placeholder,
  save,
  saving,
  onSubmit,
  onCancel,
}: {
  placeholder: string;
  /** The save button's label and what it says while the request is out. */
  save: string;
  saving: string;
  onSubmit: (body: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    box.current?.focus();
  }, []);
  const submit = (): void => {
    if (busy || text.trim() === "") return;
    setBusy(true);
    setProblem(null);
    onSubmit(text)
      .catch((failure: unknown) => setProblem(messageOf(failure)))
      .finally(() => setBusy(false));
  };
  return (
    <div className="review-comment-form">
      <textarea
        ref={box}
        aria-label="Comment"
        placeholder={placeholder}
        value={text}
        rows={3}
        disabled={busy}
        onChange={(event) => setText(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey))
            submit();
          if (event.key === "Escape") onCancel();
        }}
      />
      <div className="review-comment-actions">
        <button
          type="button"
          disabled={busy || text.trim() === ""}
          onClick={submit}
        >
          {busy ? saving : save}
        </button>
        <button type="button" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
        {problem !== null && <span className="error">{problem}</span>}
      </div>
    </div>
  );
}

const STATE_LABEL: Record<ReviewComment["state"], string> = {
  sending: "Sending…",
  starting: "Starting an agent…",
  working: "Agent working…",
  answered: "Answered",
  failed: "Failed",
};

/** One of your comments: where it is, its text, where it is on its way to the agent's answer, and the answer. */
export function CommentCard({
  comment,
  actions,
}: {
  comment: ReviewComment;
  actions: CommentActions;
}) {
  const [busy, setBusy] = useState<"again" | "dismiss" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const act = (what: "again" | "dismiss", run: () => Promise<void>): void => {
    setBusy(what);
    setProblem(null);
    run()
      .catch((failure: unknown) => setProblem(messageOf(failure)))
      .finally(() => setBusy(null));
  };
  const inProgress =
    comment.state === "sending" ||
    comment.state === "starting" ||
    comment.state === "working";
  return (
    <div
      className="review-comment"
      data-outdated={comment.outdated}
      data-state={comment.state}
    >
      <div className="review-comment-head">
        <strong>You</strong>
        <span className="muted">{lineLabel(comment)}</span>
        <span className="review-badge" data-state={comment.state}>
          {STATE_LABEL[comment.state]}
        </span>
        {comment.outdated && (
          <span
            className="review-badge review-badge-modified"
            title="The lines changed since this was written"
          >
            Outdated
          </span>
        )}
        {!inProgress && (
          <span className="review-comment-actions">
            {comment.state === "failed" && (
              <button
                type="button"
                disabled={busy !== null}
                onClick={() =>
                  act("again", () => actions.sendAgain(comment.id))
                }
              >
                {busy === "again" ? "Sending…" : "Try again"}
              </button>
            )}
            <button
              type="button"
              disabled={busy !== null}
              onClick={() => act("dismiss", () => actions.remove(comment.id))}
            >
              {busy === "dismiss" ? "Dismissing…" : "Dismiss"}
            </button>
          </span>
        )}
      </div>
      <div className="review-comment-body">{comment.body}</div>
      {comment.reply != null && (
        <div className="review-comment-reply">
          <strong>Agent</strong>{" "}
          {comment.run_id && <ChatLink runId={comment.run_id}>Chat</ChatLink>}
          <div className="review-comment-body">
            <Markdown text={comment.reply} />
          </div>
        </div>
      )}
      {comment.state === "failed" && comment.error != null && (
        <div className="error">{comment.error}</div>
      )}
      {problem !== null && <div className="error">{problem}</div>}
    </div>
  );
}

/** A review thread already on the PR: read-only. */
export function ThreadCard({ thread }: { thread: ReviewThread }) {
  return (
    <div
      className="review-comment review-thread"
      data-resolved={thread.resolved}
    >
      <div className="review-comment-head">
        <strong>On GitHub</strong>
        <span className="muted">
          {thread.line === null
            ? "file"
            : `line ${thread.line}${thread.side === "old" ? " (old)" : ""}`}
        </span>
        {thread.resolved && (
          <span className="review-badge review-badge-added">Resolved</span>
        )}
        {thread.outdated && (
          <span className="review-badge review-badge-modified">Outdated</span>
        )}
      </div>
      {thread.comments.map((comment, index) => (
        <div key={index} className="review-comment-body">
          <strong>{comment.author}</strong> {comment.body}
        </div>
      ))}
    </div>
  );
}
