// What the review view does with comments that needs no DOM: where a
// comment is, which ones sit inline in which editor, and how the panel groups
// them by file.
import type { ReviewComment, ReviewThread } from "../api/generated";

/** What an editor of the diff shows under a line: one of your comments, or a
 * thread already on the PR (read-only). */
export type InlineItem = { kind: "comment"; comment: ReviewComment } | { kind: "thread"; thread: ReviewThread };

export type CommentSide = ReviewComment["side"];

/** "line 3", "lines 3-5", "line 3 (old)", "file". */
export function lineLabel(comment: Pick<ReviewComment, "side" | "start_line" | "end_line">): string {
  if (comment.side === "file") return "file";
  const lines =
    comment.start_line === comment.end_line
      ? `line ${comment.start_line}`
      : `lines ${comment.start_line}-${comment.end_line}`;
  return comment.side === "old" ? `${lines} (old)` : lines;
}

/** Whether a comment is shown under its line in the editor of ``side``. In the
 * unified layout there is one editor, of the new side, so a comment on the old
 * side is not inline there. An outdated comment is not either: its lines are not
 * where it was written. */
function isInline(comment: ReviewComment, side: "old" | "new"): boolean {
  return comment.side === side && !comment.outdated;
}

/** What the editor of ``side`` shows under lines: the file's comments and threads
 * on that side, by line. */
export function inlineItems(comments: readonly ReviewComment[], threads: readonly ReviewThread[], side: "old" | "new"): InlineItem[] {
  const items: InlineItem[] = [
    ...comments.filter((c) => isInline(c, side)).map((comment) => ({ kind: "comment" as const, comment })),
    ...threads.filter((t) => t.side === side && t.line !== null && !t.outdated).map((thread) => ({ kind: "thread" as const, thread })),
  ];
  const line = (item: InlineItem): number => (item.kind === "comment" ? item.comment.end_line : (item.thread.line ?? 0));
  return items.sort((a, b) => line(a) - line(b));
}

/** The comments and threads the card lists above its diff instead of under a line:
 * those on the file, outdated ones, and (when ``unified``) those on the old side. */
export function offLine(
  comments: readonly ReviewComment[],
  threads: readonly ReviewThread[],
  unified: boolean,
): { comments: ReviewComment[]; threads: ReviewThread[] } {
  return {
    comments: comments.filter((c) => c.side === "file" || c.outdated || (unified && c.side === "old")),
    threads: threads.filter((t) => t.line === null || t.outdated || (unified && t.side === "old")),
  };
}

/** The comments grouped by file, in the order of ``order`` (the files' paths as the tree lists them);
 * comments of a file that is not in the diff come last. */
export function groupByPath(comments: readonly ReviewComment[], order: readonly string[]): { path: string; comments: ReviewComment[] }[] {
  const byPath = new Map<string, ReviewComment[]>();
  for (const comment of comments) byPath.set(comment.path, [...(byPath.get(comment.path) ?? []), comment]);
  const rank = (path: string): number => {
    const found = order.indexOf(path);
    return found === -1 ? order.length : found;
  };
  return [...byPath.entries()]
    .sort(([a], [b]) => rank(a) - rank(b))
    .map(([path, list]) => ({
      path,
      comments: [...list].sort((a, b) => a.start_line - b.start_line || a.id - b.id),
    }));
}

/** How the review submitted from a branch's Review view is going, as the
 * server's latest event said; ``n`` counts the events so one is told from the
 * last. */
export interface ReviewOutcome {
  n: number;
  state: "started" | "done" | "failed";
  reason: string | null;
  url: string | null;
}
