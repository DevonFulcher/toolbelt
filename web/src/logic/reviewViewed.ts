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

export function isViewed(marks: ViewedMarks, file: ReviewChangedFile): boolean {
  return marks[file.path] === file.blob;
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
  const paths = Object.keys(next);
  for (const stale of paths.slice(0, Math.max(0, paths.length - MAX_MARKS))) delete next[stale];
  try {
    storage.setItem(`${KEY_PREFIX}${repo}`, JSON.stringify(next));
  } catch {
    // Storage full or blocked: the marks last for this page only.
  }
  return next;
}
