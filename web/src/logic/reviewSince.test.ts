import { beforeEach, describe, expect, test } from "vitest";
import type { ReviewChangedFile, ReviewSinceViewed } from "../api/generated";
import {
  loadDiffMode,
  forgetLegacyViewedRevisions,
  legacyViewedRevisions,
  parseSinceKey,
  saveDiffMode,
  setViewedRevision,
  shownDiff,
  sinceKey,
  viewedSinceRequests,
} from "./reviewSince";

const file = (
  path: string,
  blob = "a:b",
  over: Partial<ReviewChangedFile> = {},
): ReviewChangedFile => ({
  path,
  old_path: null,
  status: "M",
  added: 10,
  deleted: 4,
  binary: false,
  blob,
  ...over,
});

const since = (over: Partial<ReviewSinceViewed> = {}): ReviewSinceViewed => ({
  path: "a.py",
  viewed_commit: "1".repeat(40),
  acknowledged_commit: "1".repeat(40),
  state: "changed",
  commits: 2,
  file: file("a.py", "c:d", { added: 1, deleted: 1 }),
  ...over,
});

beforeEach(() => localStorage.clear());

describe("viewed revisions", () => {
  test("un-viewing clears the revision", () => {
    const marked = setViewedRevision({}, "a.py", "c1");

    expect(marked).toEqual({ "a.py": "c1" });
    expect(setViewedRevision(marked, "a.py", null)).toEqual({});
  });

  test("viewing again at a later commit replaces the revision", () => {
    const first = setViewedRevision({}, "a.py", "c1");

    expect(setViewedRevision(first, "a.py", "c2")).toEqual({ "a.py": "c2" });
  });

  test("revisions an older page kept in the browser are read and forgotten", () => {
    localStorage.setItem("toolbelt.review.viewedAt.5", '{"a.py":"c1"}');
    expect(legacyViewedRevisions(localStorage, 5)).toEqual({ "a.py": "c1" });
    expect(legacyViewedRevisions(localStorage, 6)).toEqual({});

    forgetLegacyViewedRevisions(localStorage, 5);
    expect(legacyViewedRevisions(localStorage, 5)).toEqual({});
  });

  test("a broken saved value reads as no revisions", () => {
    localStorage.setItem("toolbelt.review.viewedAt.5", "{nope");

    expect(legacyViewedRevisions(localStorage, 5)).toEqual({});
  });
});

describe("diff mode", () => {
  test("the branch diff is the default and the choice is kept", () => {
    expect(loadDiffMode(localStorage)).toBe("branch");
    saveDiffMode(localStorage, "since");
    expect(loadDiffMode(localStorage)).toBe("since");
  });
});

describe("viewedSinceRequests", () => {
  test("asks only about files viewed at a commit whose contents changed since", () => {
    const files = [
      file("same.py", "a:b"),
      file("edited.py", "a:z"),
      file("never.py"),
      file("old-mark.py", "a:z"),
      file("untracked.py", "a:z"),
    ];
    const marks = {
      "same.py": "a:b",
      "edited.py": "a:b",
      "old-mark.py": "unviewed:a:b",
      "untracked.py": "a:b",
    };
    const revisions = {
      "same.py": "c1",
      "edited.py": "c2",
      "old-mark.py": "c3",
    };

    expect(viewedSinceRequests(marks, revisions, files)).toEqual([
      { path: "edited.py", commit: "c2" },
    ]);
  });
});

describe("sinceKey", () => {
  test("names the path and the viewed commit, and a path alone is not one", () => {
    expect(parseSinceKey(sinceKey("src/a.py", "c1"))).toEqual({
      path: "src/a.py",
      viewedCommit: "c1",
    });
    expect(parseSinceKey("src/a.py")).toBeNull();
  });
});

describe("shownDiff", () => {
  const base = file("a.py");

  test("a file with nothing known of its viewing shows the base diff", () => {
    expect(shownDiff(base, undefined, "since", false)).toEqual({
      file: base,
      viewedCommit: null,
      changedSince: null,
      viewedGone: false,
    });
  });

  test("in since mode a file changed since viewed shows the diff since, with its own counts", () => {
    const shown = shownDiff(base, since(), "since", false);

    expect(shown.viewedCommit).toBe("1".repeat(40));
    expect(shown.file.added).toBe(1);
    expect(shown.changedSince).toEqual({
      viewedCommit: "1".repeat(40),
      acknowledgedCommit: "1".repeat(40),
      commits: 2,
    });
  });

  test("in branch mode it shows the base diff but still says it changed since viewed", () => {
    const shown = shownDiff(base, since(), "branch", false);

    expect(shown.file).toBe(base);
    expect(shown.viewedCommit).toBeNull();
    expect(shown.changedSince?.commits).toBe(2);
  });

  test("flipping a file turns the mode around for that file", () => {
    expect(shownDiff(base, since(), "since", true).viewedCommit).toBeNull();
    expect(shownDiff(base, since(), "branch", true).viewedCommit).toBe(
      "1".repeat(40),
    );
  });

  test("a file unchanged since viewed shows the base diff whatever the mode", () => {
    const unchanged = since({ state: "unchanged", file: null, commits: 0 });

    expect(shownDiff(base, unchanged, "since", false)).toEqual({
      file: base,
      viewedCommit: null,
      changedSince: null,
      viewedGone: false,
    });
  });

  test("a viewed revision no longer on the branch falls back to the base diff and says so", () => {
    const gone = since({ state: "gone", file: null, commits: 0 });

    expect(shownDiff(base, gone, "since", false)).toEqual({
      file: base,
      viewedCommit: null,
      changedSince: null,
      viewedGone: true,
    });
  });
});
