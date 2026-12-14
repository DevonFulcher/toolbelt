// The files marked "Viewed" in the review, kept in the browser. A mark is for a
// file's contents (its `blob` id): the file's diff changing, by a new commit
// that touches it, clears the mark, and an unrelated commit or a rebase keeps it.
import type { ReviewChangedFile } from "../api/generated";

const KEY_PREFIX = "toolbelt.review.viewed.";
/** The oldest marks go first past this many for a repo. */
const MAX_MARKS = 3000;

/** The blob id each viewed path was marked at. */
export type ViewedMarks = Record<string, string>;

export function loadViewed(storage: Storage, repo: number): ViewedMarks {
  try {
    const parsed: unknown = JSON.parse(storage.getItem(`${KEY_PREFIX}${repo}`) ?? "{}");
    return typeof parsed === "object" && parsed !== null ? (parsed as ViewedMarks) : {};
  } catch {
    return {};
  }
}

/** The mark of a test file the reviewer un-viewed, so it is not marked again on load. */
const unviewedMark = (file: ReviewChangedFile): string => `unviewed:${file.blob}`;

/** Whether a mark is a test file's un-view rather than a blob id. */
export const isUnviewedMark = (mark: string): boolean => mark.startsWith("unviewed:");

/** Whether a path is a test file: `test` or `tests` is a word of its name or of a directory (`tests/`, `test_x.py`, `x.test.ts`, `x_test.go`). */
export const isTestPath = (path: string): boolean => /(^|[^a-z0-9])tests?([^a-z0-9]|$)/i.test(path);

/** A file that starts viewed: a test file, or a deleted one (there is nothing new to read in it). */
const startsViewed = (file: ReviewChangedFile): boolean => isTestPath(file.path) || file.status === "D";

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

/** The marks with `file` marked (or not), saved for the repo. */
export function setViewed(
  storage: Storage,
  repo: number,
  marks: ViewedMarks,
  file: ReviewChangedFile,
  viewed: boolean,
): ViewedMarks {
  const next: ViewedMarks = { ...marks };
  // Delete first so a re-marked file counts as the newest.
  delete next[file.path];
  if (viewed) next[file.path] = file.blob;
  else if (startsViewed(file)) next[file.path] = unviewedMark(file);
  const paths = Object.keys(next);
  for (const stale of paths.slice(0, Math.max(0, paths.length - MAX_MARKS))) delete next[stale];
  try {
    storage.setItem(`${KEY_PREFIX}${repo}`, JSON.stringify(next));
  } catch {
    // Storage full or blocked: the marks last for this page only.
  }
  return next;
}
