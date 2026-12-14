import { describe, expect, test } from "vitest";
import type { ReviewChangedFile } from "../api/generated";
import cases from "./reviewViewedCases.json";
import {
  countViewed,
  forgetLegacyViewed,
  isViewed,
  legacyViewed,
  markFor,
  remainingLines,
  setViewed,
  type ViewedMarks,
  viewedPercent,
} from "./reviewViewed";

const file = (path: string, blob = "a:b"): ReviewChangedFile => ({
  path,
  old_path: null,
  status: "M",
  added: 1,
  deleted: 0,
  binary: false,
  blob,
});

// The table the server's rules are tested against too (tests/test_review_viewed.py).
describe("the viewed rules shared with the server", () => {
  test.each(cases.is_viewed)("$name", ({ file: changed, marks, viewed }) => {
    expect(isViewed(marks as ViewedMarks, changed as ReviewChangedFile)).toBe(viewed);
  });

  test.each(cases.set)("$name", ({ file: changed, viewed, mark }) => {
    expect(markFor(changed as ReviewChangedFile, viewed)).toBe(mark);
  });
});

describe("viewed marks", () => {
  test("unmarking removes the mark and the counter counts the files still viewed", () => {
    const files = [file("a.py"), file("b.py"), file("c.py")];
    let marks = setViewed({}, files[0], true);
    marks = setViewed(marks, files[1], true);
    expect(countViewed(marks, files)).toBe(2);

    marks = setViewed(marks, files[0], false);
    expect(countViewed(marks, files)).toBe(1);
    expect(marks).toEqual({ "b.py": "a:b" });
  });

  test("the lines left are those of the files not viewed", () => {
    const files = [
      { ...file("a.py"), added: 10, deleted: 2 },
      { ...file("tests/a.py"), added: 50, deleted: 5 },
      { ...file("b.py"), added: 3, deleted: 1 },
    ];
    const marks = setViewed({}, files[2], true);

    expect(remainingLines(marks, files)).toEqual({ added: 10, deleted: 2, totalLines: 71, remainingLines: 12 });
  });

  test("the percent viewed is whole, and a branch with no lines is all viewed", () => {
    expect(viewedPercent(0, 0)).toBe(100);
    expect(viewedPercent(3, 2)).toBe(33);
    expect(viewedPercent(10, 0)).toBe(100);
  });
});

describe("marks an older page kept in the browser", () => {
  test("are read once and forgotten", () => {
    localStorage.clear();
    expect(legacyViewed(localStorage, 5)).toBeNull();
    localStorage.setItem("toolbelt.review.viewed.5", '{"a.py":"a:b"}');
    expect(legacyViewed(localStorage, 5)).toEqual({ "a.py": "a:b" });

    forgetLegacyViewed(localStorage, 5);
    expect(legacyViewed(localStorage, 5)).toBeNull();
  });

  test("garbage reads as no marks", () => {
    localStorage.setItem("toolbelt.review.viewed.5", "{nope");
    expect(legacyViewed(localStorage, 5)).toEqual({});
    localStorage.clear();
  });
});
