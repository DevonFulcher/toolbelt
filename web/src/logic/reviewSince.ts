// "Diff since reviewed": the branch head each file was marked Viewed at (kept in
// the browser beside the marks), what changed in the file since, and which diff
// a card shows. A mark says *which contents* were viewed (see reviewViewed.ts);
// this says *at which commit*, so a later edit can be diffed against what was seen.
import type { ReviewChangedFile, ReviewSinceViewed } from "../api/generated";
import { isUnviewedMark, type ViewedMarks } from "./reviewViewed";

const REVISIONS_PREFIX = "toolbelt.review.viewedAt.";
const MODE_KEY = "toolbelt.review.diffMode";

/** The branch head commit each viewed path was marked at. */
export type ViewedRevisions = Record<string, string>;

/** Which diff every file shows: against the base branch, or since it was viewed. */
export type DiffMode = "branch" | "since";

/** The revisions an older page kept in the browser (they live on the server now: the page uploads these once). */
export function legacyViewedRevisions(
  storage: Storage,
  repo: number,
): ViewedRevisions {
  try {
    const parsed: unknown = JSON.parse(
      storage.getItem(`${REVISIONS_PREFIX}${repo}`) ?? "{}",
    );
    return typeof parsed === "object" && parsed !== null
      ? (parsed as ViewedRevisions)
      : {};
  } catch {
    return {};
  }
}

export function forgetLegacyViewedRevisions(
  storage: Storage,
  repo: number,
): void {
  storage.removeItem(`${REVISIONS_PREFIX}${repo}`);
}

/** The revisions with ``path`` marked at ``commit`` (``null``: un-viewed, so it has none). */
export function setViewedRevision(
  revisions: ViewedRevisions,
  path: string,
  commit: string | null,
): ViewedRevisions {
  const next: ViewedRevisions = { ...revisions };
  delete next[path];
  if (commit !== null) next[path] = commit;
  return next;
}

export const loadDiffMode = (storage: Storage): DiffMode =>
  storage.getItem(MODE_KEY) === "since" ? "since" : "branch";

export function saveDiffMode(storage: Storage, mode: DiffMode): void {
  try {
    storage.setItem(MODE_KEY, mode);
  } catch {
    // Blocked storage: the choice lasts for this page only.
  }
}

/** The files marked Viewed at some commit whose contents have changed since (a mark of other contents), to ask the server what changed. */
export function viewedSinceRequests(
  marks: ViewedMarks,
  revisions: ViewedRevisions,
  files: readonly ReviewChangedFile[],
): { path: string; commit: string }[] {
  const requests: { path: string; commit: string }[] = [];
  for (const file of files) {
    const mark = marks[file.path];
    const commit = revisions[file.path];
    if (
      mark !== undefined &&
      !isUnviewedMark(mark) &&
      mark !== file.blob &&
      commit !== undefined
    ) {
      requests.push({ path: file.path, commit });
    }
  }
  return requests;
}

/** The loader's key of a file's diff since ``viewedCommit`` (a file's base diff is keyed by its path). */
export const sinceKey = (path: string, viewedCommit: string): string =>
  `${path}\0since\0${viewedCommit}`;

/** The path and commit in a ``sinceKey``; ``null`` for a base diff's key. */
export function parseSinceKey(
  key: string,
): { path: string; viewedCommit: string } | null {
  const parts = key.split("\0");
  return parts.length === 3 && parts[1] === "since"
    ? { path: parts[0], viewedCommit: parts[2] }
    : null;
}

export const shortCommit = (commit: string): string => commit.slice(0, 7);

/** What a card shows of its file: which diff, and what to say about the viewed revision. */
export interface ShownDiff {
  /** The file as the shown diff changes it (its status and line counts). */
  file: ReviewChangedFile;
  /** The commit the diff starts from (``null``: the merge base, "vs base"). */
  viewedCommit: string | null;
  /** The viewed revision the file changed since (``null``: it was not viewed, or it has not changed). */
  changedSince: {
    viewedCommit: string;
    acknowledgedCommit: string;
    commits: number;
  } | null;
  /** The file was viewed at a commit no longer on the branch. */
  viewedGone: boolean;
}

/** The diff a card shows: since the viewed revision when the file changed since
 * it and ``mode`` (turned the other way by ``flipped``, this one file's choice) says so. */
export function shownDiff(
  file: ReviewChangedFile,
  since: ReviewSinceViewed | undefined,
  mode: DiffMode,
  flipped: boolean,
): ShownDiff {
  if (since === undefined)
    return { file, viewedCommit: null, changedSince: null, viewedGone: false };
  if (since.state === "gone")
    return { file, viewedCommit: null, changedSince: null, viewedGone: true };
  if (since.state === "unchanged" || since.file === null) {
    return { file, viewedCommit: null, changedSince: null, viewedGone: false };
  }
  const changedSince = {
    viewedCommit: since.viewed_commit,
    acknowledgedCommit: since.acknowledged_commit,
    commits: since.commits,
  };
  const wantSince = (mode === "since") !== flipped;
  return wantSince
    ? {
        file: since.file,
        viewedCommit: since.viewed_commit,
        changedSince,
        viewedGone: false,
      }
    : { file, viewedCommit: null, changedSince, viewedGone: false };
}
