// The files marked "Viewed" in the review, kept in the browser. A mark is for a
// file's contents (its `blob` id): the file's diff changing, by a new commit
// that touches it, clears the mark, and an unrelated commit or a rebase keeps it.
import type { ReviewChangedFile } from "../api/generated";

const KEY_PREFIX = "toolbelt.review.viewed.";

/** The blob id each viewed path was marked at. */
export type ViewedMarks = Record<string, string>;

/** The marks an older page kept in the browser (they live on the server now: the page uploads these once). */
export function legacyViewed(storage: Storage, repo: number): ViewedMarks | null {
  const stored = storage.getItem(`${KEY_PREFIX}${repo}`);
  if (stored === null) return null;
  try {
    const parsed: unknown = JSON.parse(stored);
    return typeof parsed === "object" && parsed !== null ? (parsed as ViewedMarks) : {};
  } catch {
    return {};
  }
}

export function forgetLegacyViewed(storage: Storage, repo: number): void {
  storage.removeItem(`${KEY_PREFIX}${repo}`);
}

/** The mark of a test file the reviewer un-viewed, so it is not marked again on load. */
const unviewedMark = (file: ReviewChangedFile): string => `unviewed:${file.blob}`;

/** Whether a mark is a test file's un-view rather than a blob id. */
export const isUnviewedMark = (mark: string): boolean => mark.startsWith("unviewed:");

/** Whether a path is a test file: `test` or `tests` is a word of its name or of a directory (`tests/`, `test_x.py`, `x.test.ts`, `x_test.go`). */
export const isTestPath = (path: string): boolean => /(^|[^a-z0-9])tests?([^a-z0-9]|$)/i.test(path);

/** A file that starts viewed: a test file, a deleted one, or an empty one (no lines added or removed, not binary): there is nothing new to read in it. */
const startsViewed = (file: ReviewChangedFile): boolean =>
  isTestPath(file.path) || file.status === "D" || (file.added === 0 && file.deleted === 0 && !file.binary);

/** Viewed by the reviewer at the file's current contents, or a test or deleted file nobody has marked (a mark of older contents, or an un-view, makes it not viewed). */
export function isViewed(marks: ViewedMarks, file: ReviewChangedFile): boolean {
  const mark = marks[file.path];
  return mark === undefined ? startsViewed(file) : mark === file.blob;
}

/** The lines of the files not yet viewed, and the lines of all of them. */
export function remainingLines(marks: ViewedMarks, files: readonly ReviewChangedFile[]) {
  const sums = { added: 0, deleted: 0, totalLines: 0, remainingLines: 0 };
  for (const file of files) {
    sums.totalLines += file.added + file.deleted;
    if (isViewed(marks, file)) continue;
    sums.added += file.added;
    sums.deleted += file.deleted;
    sums.remainingLines += file.added + file.deleted;
  }
  return sums;
}

export function countViewed(marks: ViewedMarks, files: readonly ReviewChangedFile[]): number {
  return files.filter((file) => isViewed(marks, file)).length;
}

/** The mark kept after `file` is ticked or unticked (`null`: none): what the server keeps too (`ViewedMarks.mark_for` in `review_viewed.py`). */
export function markFor(file: ReviewChangedFile, viewed: boolean): string | null {
  if (viewed) return file.blob;
  return startsViewed(file) ? unviewedMark(file) : null;
}

/** The marks with `file` marked (or not). */
export function setViewed(marks: ViewedMarks, file: ReviewChangedFile, viewed: boolean): ViewedMarks {
  const next: ViewedMarks = { ...marks };
  delete next[file.path];
  const mark = markFor(file, viewed);
  if (mark !== null) next[file.path] = mark;
  return next;
}

/** The share of changed lines viewed, in whole percent (a branch with no lines is all viewed). */
export const viewedPercent = (totalLines: number, remaining: number): number =>
  totalLines === 0 ? 100 : Math.floor(((totalLines - remaining) / totalLines) * 100);
