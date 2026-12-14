// The review's summary panel at the top of the Review view: your
// comments by file (click to jump to the line), an overall summary, and the
// verdict. "Acknowledge all files" marks every file acknowledged (on any branch, posting
// nothing); "Request changes" is submitted in the background: the buttons say
// what they are doing and the outcome arrives as an event.
import { useEffect, useRef, useState } from "react";
import type { ReviewComment, ReviewCommentList, ReviewVerdict } from "../api/generated";
import { groupByPath, lineLabel, type ReviewOutcome } from "../logic/reviewComments";

const IN_PROGRESS: Record<ReviewVerdict, string> = {
  approve: "Approving…",
  request_changes: "Requesting changes…",
  comment: "Posting review…",
};

export function ReviewSummary({
  commentList,
  order,
  outcome,
  inView,
  fileCount,
  onJump,
  onSubmit,
  onApproveAll,
}: {
  commentList: ReviewCommentList | null;
  /** The files' paths in the tree's order. */
  order: readonly string[];
  /** The latest event about this branch's review (``null``: none yet). */
  outcome: ReviewOutcome | null;
  /** The file in view. */
  inView: string | null;
  /** How many files the review lists. */
  fileCount: number;
  onJump: (comment: ReviewComment) => void;
  /** Starts the submit: resolves once the server accepted it, rejects with why not. */
  onSubmit: (verdict: ReviewVerdict, summary: string, path: string | null) => Promise<void>;
  /** Marks every file acknowledged: resolves once the server kept the marks, rejects with why not. */
  onApproveAll: () => Promise<void>;
}) {
  const [summary, setSummary] = useState("");
  const [busy, setBusy] = useState<ReviewVerdict | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [approving, setApproving] = useState(false);
  const [approved, setApproved] = useState<number | null>(null);
  const [posted, setPosted] = useState<string | null>(null);
  // An event older than the page's mount is not about a review made here.
  const seen = useRef(outcome?.n ?? 0);
  useEffect(() => {
    if (outcome === null || outcome.n <= seen.current) return;
    seen.current = outcome.n;
    if (outcome.state === "started") return;
    setBusy(null);
    if (outcome.state === "done") {
      setSummary("");
      setProblem(null);
      setPosted(outcome.url ?? "");
    } else {
      setProblem(outcome.reason ?? "The review was not submitted.");
    }
  }, [outcome]);
  // A review begun in another tab, or before a reload, still shows in progress.
  const active = busy ?? commentList?.submitting ?? null;
  const groups = groupByPath(commentList?.comments ?? [], order);
  const count = commentList?.comments.length ?? 0;
  const target = commentList?.target ?? "none";
  const submit = (verdict: ReviewVerdict): void => {
    setBusy(verdict);
    setProblem(null);
    setPosted(null);
    onSubmit(verdict, summary, inView).catch((failure: unknown) => {
      setBusy(null);
      setProblem(failure instanceof Error ? failure.message : String(failure));
    });
  };
  const approveAll = (): void => {
    setApproving(true);
    setProblem(null);
    setApproved(null);
    onApproveAll()
      .then(() => setApproved(fileCount))
      .catch((failure: unknown) => setProblem(failure instanceof Error ? failure.message : String(failure)))
      .finally(() => setApproving(false));
  };
  const idle = active === null && !approving && commentList !== null && target !== "none";
  const needsText = summary.trim() === "" && count === 0;
  return (
    <section className="review-conversation" aria-label="Review summary">
      <div className="review-summary-head">
        <strong>Review</strong>
        <span className="muted">{` · ${count} comment${count === 1 ? "" : "s"}`}</span>
        {target === "personal" && <span className="muted">No PR yet: this is your personal review.</span>}
      </div>
      {groups.map((group) => (
        <div key={group.path} className="review-summary-file">
          <div className="review-summary-path">{group.path}</div>
          <ul>
            {group.comments.map((comment) => (
              <li key={comment.id}>
                <button type="button" className="review-summary-jump" onClick={() => onJump(comment)}>
                  {lineLabel(comment)}
                </button>
                {comment.outdated && <span className="review-badge review-badge-modified">Outdated</span>}
                <span className="review-summary-text">{comment.body}</span>
              </li>
            ))}
          </ul>
        </div>
      ))}
      <textarea
        aria-label="Review summary"
        placeholder="An overall summary (for Request changes)"
        value={summary}
        rows={3}
        disabled={active !== null}
        onChange={(event) => setSummary(event.target.value)}
      />
      <div className="review-verdict-actions">
        <button type="button" disabled={approving || active !== null} onClick={approveAll}>
          {approving ? "Acknowledging…" : "Acknowledge all files"}
        </button>
        <button
          type="button"
          disabled={!idle || needsText}
          title={needsText ? "Write a summary or add a comment first" : undefined}
          onClick={() => submit("request_changes")}
        >
          {active === "request_changes" ? IN_PROGRESS.request_changes : "Request changes"}
        </button>
      </div>
      {target === "none" && commentList?.reason != null && <div className="muted">{commentList.reason}</div>}
      <div className="muted">
        Acknowledge all files acknowledges every file's current diff; nothing is posted or submitted. Files already acknowledged stay as they are.
      </div>
      {target === "personal" && (
        <div className="muted">
          Request changes goes to the files with comments, or to the file in view when none has one; the summary and the comments become the note.
        </div>
      )}
      {approved !== null && <div className="muted">{`All ${approved} file${approved === 1 ? "" : "s"} acknowledged`}</div>}
      {active !== null && <div className="muted">Recording your review…</div>}
      {posted !== null && (
        <div className="muted">
          Review recorded
        </div>
      )}
      {problem !== null && <div className="error">{problem}</div>}
    </section>
  );
}
