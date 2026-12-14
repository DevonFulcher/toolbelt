import { beforeEach, describe, expect, test } from "vitest";
import type { ReviewChangedFile } from "../api/generated";
import { countViewed, isTestPath, isViewed, loadViewed, remainingLines, setViewed } from "./reviewViewed";

const file = (path: string, blob = "a:b"): ReviewChangedFile => ({
  path,
  old_path: null,
  status: "M",
  added: 1,
  deleted: 0,
  binary: false,
  blob,
});

beforeEach(() => localStorage.clear());

describe("viewed marks", () => {
  test("a mark is saved for the repo and read back", () => {
    const marks = setViewed(localStorage, 5, {}, file("a.py"), true);

    expect(loadViewed(localStorage, 5)).toEqual(marks);
    expect(loadViewed(localStorage, 6)).toEqual({});
    expect(isViewed(marks, file("a.py"))).toBe(true);
  });

  test("a file whose contents changed is not viewed any more", () => {
    const marks = setViewed(localStorage, 5, {}, file("a.py", "a:b"), true);

    expect(isViewed(marks, file("a.py", "a:c"))).toBe(false);
  });

  test("unmarking removes the mark and the counter counts the files still viewed", () => {
    const files = [file("a.py"), file("b.py"), file("c.py")];
    let marks = setViewed(localStorage, 5, {}, files[0], true);
    marks = setViewed(localStorage, 5, marks, files[1], true);
    expect(countViewed(marks, files)).toBe(2);

    marks = setViewed(localStorage, 5, marks, files[0], false);
    expect(countViewed(marks, files)).toBe(1);
    expect(loadViewed(localStorage, 5)).toEqual({ "b.py": "a:b" });
  });

  test("garbage in storage reads as no marks", () => {
    localStorage.setItem("toolbelt.review.viewed.5", "{nope");

    expect(loadViewed(localStorage, 5)).toEqual({});
  });
});

describe("test files", () => {
  test.each(["tests/unit/a.py", "src/test_a.py", "a_test.go", "web/a.test.ts", "test/a.py"])("%s is a test file", (path) => {
    expect(isTestPath(path)).toBe(true);
  });

  test.each(["src/latest.py", "src/contest/a.py", "attest.py"])("%s is not", (path) => {
    expect(isTestPath(path)).toBe(false);
  });

  test("a test file is viewed until the reviewer un-views it, and stays so", () => {
    const test_file = file("tests/a.py");
    expect(isViewed({}, test_file)).toBe(true);

    const marks = setViewed(localStorage, 5, {}, test_file, false);
    expect(isViewed(marks, test_file)).toBe(false);
    expect(isViewed(loadViewed(localStorage, 5), test_file)).toBe(false);
  });

  test("a deleted file is viewed until the reviewer un-views it, like a test file", () => {
    const deleted = { ...file("src/old.py"), status: "D" as const };
    expect(isViewed({}, deleted)).toBe(true);

    const marks = setViewed(localStorage, 5, {}, deleted, false);
    expect(isViewed(marks, deleted)).toBe(false);
    expect(isViewed({}, file("src/old.py"))).toBe(false);
  });

  test("a test file edited after it was marked is not viewed any more", () => {
    const viewed = setViewed(localStorage, 5, {}, file("tests/a.py"), true);
    expect(isViewed(viewed, file("tests/a.py"))).toBe(true);
    expect(isViewed(viewed, file("tests/a.py", "a:c"))).toBe(false);
  });

  test("the lines left are those of the files not viewed", () => {
    const files = [
      { ...file("a.py"), added: 10, deleted: 2 },
      { ...file("tests/a.py"), added: 50, deleted: 5 },
      { ...file("b.py"), added: 3, deleted: 1 },
    ];
    const marks = setViewed(localStorage, 5, {}, files[2], true);

    expect(remainingLines(marks, files)).toEqual({ added: 10, deleted: 2, totalLines: 71, remainingLines: 12 });
  });
});
