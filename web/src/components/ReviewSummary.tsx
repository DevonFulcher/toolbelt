// The review's summary panel at the top of the Review view: your draft
// comments by file (click to jump to the line), an overall summary, and the
// verdict: Approve, Request changes, Comment. Submitting is in the background:
// the buttons say what they are doing and the outcome arrives as an event.
import { useEffect, useRef, useState } from "react";
import type { ReviewComment, ReviewDrafts, ReviewVerdict } from "../api/generated";
import { groupByPath, lineLabel, type ReviewOutcome } from "../logic/reviewComments";

const IN_PROGRESS: Record<ReviewVerdict, string> = {
  approve: "Approving…",
  request_changes: "Requesting changes…",
  comment: "Posting review…",
};

export function ReviewSummary({
  drafts,
  order,
  outcome,
  inView,
  onJump,
  onSubmit,
}: {
  drafts: ReviewDrafts | null;
  /** The files' paths in the tree's order. */
  order: readonly string[];
  /** The latest event about this branch's review (``null``: none yet). */
  outcome: ReviewOutcome | null;
  /** The file in view. */
  inView: string | null;
  onJump: (comment: ReviewComment) => void;
  /** Starts the submit: resolves once the server accepted it, rejects with why not. */
  onSubmit: (verdict: ReviewVerdict, summary: string, path: string | null) => Promise<void>;
}) {
  const [summary, setSummary] = useState("");
  const [busy, setBusy] = useState<ReviewVerdict | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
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
  const active = busy ?? drafts?.submitting ?? null;
  const groups = groupByPath(drafts?.comments ?? [], order);
  const count = drafts?.comments.length ?? 0;
  const target = drafts?.target ?? "none";
  const submit = (verdict: ReviewVerdict): void => {
    setBusy(verdict);
    setProblem(null);
    setPosted(null);
    onSubmit(verdict, summary, inView).catch((failure: unknown) => {
      setBusy(null);
      setProblem(failure instanceof Error ? failure.message : String(failure));
    });
  };
  const idle = active === null && drafts !== null && target !== "none";
  const button = (verdict: ReviewVerdict, label: string, needsText: boolean) => (
    <button
      type="button"
      disabled={!idle || (needsText && summary.trim() === "" && count === 0)}
      title={needsText && summary.trim() === "" && count === 0 ? "Write a summary or add a comment first" : undefined}
      onClick={() => submit(verdict)}
    >
      {active === verdict ? IN_PROGRESS[verdict] : label}
    </button>
  );
  return (
    <section className="review-conversation" aria-label="Review summary">
      <div className="review-summary-head">
        <strong>Review</strong>
        <span className="muted">{` · ${count} draft comment${count === 1 ? "" : "s"}`}</span>
        {drafts?.pr_url != null && (
          <a href={drafts.pr_url} target="_blank" rel="noreferrer" className="muted">
            Posts to the PR on GitHub
          </a>
        )}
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
        placeholder="An overall summary (optional for Approve)"
        value={summary}
        rows={3}
        disabled={active !== null}
        onChange={(event) => setSummary(event.target.value)}
      />
      <div className="review-verdict-actions">
        {button("approve", target === "personal" ? "Approve all files" : "Approve", false)}
        {button("request_changes", "Request changes", true)}
        {target !== "personal" && button("comment", "Comment", true)}
      </div>
      {target === "none" && drafts?.reason != null && <div className="muted">{drafts.reason}</div>}
      {target === "personal" && (
        <div className="muted">
          Approve all files approves every file's current diff. Request changes goes to the files with comments, or to the file in view when none has one;
          the summary and the comments become the note.
        </div>
      )}
      {active !== null && <div className="muted">{target === "pr" ? "Posting to GitHub…" : "Recording your review…"}</div>}
      {posted !== null && (
        <div className="muted">
          Review submitted
          {posted !== "" && (
            <>
              {": "}
              <a href={posted} target="_blank" rel="noreferrer">
                {posted}
              </a>
            </>
          )}
        </div>
      )}
      {problem !== null && <div className="error">{problem}</div>}
    </section>
  );
}
