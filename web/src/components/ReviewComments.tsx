// The comment pieces of the review view: the form that writes one, a draft
// (edit, delete), and a thread already on the PR. They render both inside the
// diff editors (under a line, see reviewCommentWidgets) and in the card's own
// list (comments on a file, outdated ones).
import { useEffect, useRef, useState } from "react";
import type { ReviewComment, ReviewThread } from "../api/generated";
import { lineLabel } from "../logic/reviewComments";

/** What a new comment is on. */
export interface NewComment {
  path: string;
  old_path: string | null;
  side: ReviewComment["side"];
  start_line: number;
  end_line: number;
  body: string;
}

/** What the diff does to the drafts; each rejects with the server's reason. */
export interface CommentActions {
  add(comment: NewComment): Promise<void>;
  edit(id: number, body: string): Promise<void>;
  remove(id: number): Promise<void>;
}

export const messageOf = (error: unknown): string => (error instanceof Error ? error.message : String(error));

/** A box to write a comment in. Cmd/Ctrl-Enter saves, Escape cancels. */
export function CommentForm({
  initial = "",
  placeholder,
  save,
  saving,
  onSubmit,
  onCancel,
}: {
  initial?: string;
  placeholder: string;
  /** The save button's label and what it says while the request is out. */
  save: string;
  saving: string;
  onSubmit: (body: string) => Promise<void>;
  onCancel: () => void;
}) {
  const [text, setText] = useState(initial);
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
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) submit();
          if (event.key === "Escape") onCancel();
        }}
      />
      <div className="review-comment-actions">
        <button type="button" disabled={busy || text.trim() === ""} onClick={submit}>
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

/** One of your drafts: where it is, its text, and edit and delete until the review is submitted. */
export function CommentCard({ comment, actions }: { comment: ReviewComment; actions: CommentActions }) {
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [problem, setProblem] = useState<string | null>(null);
  const remove = (): void => {
    setDeleting(true);
    setProblem(null);
    actions.remove(comment.id).catch((failure: unknown) => {
      setProblem(messageOf(failure));
      setDeleting(false);
    });
  };
  return (
    <div className="review-comment" data-outdated={comment.outdated}>
      <div className="review-comment-head">
        <strong>Draft</strong>
        <span className="muted">{lineLabel(comment)}</span>
        {comment.outdated && (
          <span className="review-badge review-badge-modified" title="The lines changed since this was written">
            Outdated
          </span>
        )}
        {!editing && (
          <span className="review-comment-actions">
            <button type="button" disabled={deleting} onClick={() => setEditing(true)}>
              Edit
            </button>
            <button type="button" disabled={deleting} onClick={remove}>
              {deleting ? "Deleting…" : "Delete"}
            </button>
          </span>
        )}
      </div>
      {editing ? (
        <CommentForm
          initial={comment.body}
          placeholder="Comment"
          save="Save"
          saving="Saving…"
          onSubmit={(body) => actions.edit(comment.id, body).then(() => setEditing(false))}
          onCancel={() => setEditing(false)}
        />
      ) : (
        <div className="review-comment-body">{comment.body}</div>
      )}
      {problem !== null && <div className="error">{problem}</div>}
    </div>
  );
}

/** A review thread already on the PR: read-only. */
export function ThreadCard({ thread }: { thread: ReviewThread }) {
  return (
    <div className="review-comment review-thread" data-resolved={thread.resolved}>
      <div className="review-comment-head">
        <strong>On GitHub</strong>
        <span className="muted">{thread.line === null ? "file" : `line ${thread.line}${thread.side === "old" ? " (old)" : ""}`}</span>
        {thread.resolved && <span className="review-badge review-badge-added">Resolved</span>}
        {thread.outdated && <span className="review-badge review-badge-modified">Outdated</span>}
      </div>
      {thread.comments.map((comment, index) => (
        <div key={index} className="review-comment-body">
          <strong>{comment.author}</strong> {comment.body}
        </div>
      ))}
    </div>
  );
}
