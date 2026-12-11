import { beforeEach, describe, expect, test } from "vitest";
import type { ReviewChangedFile } from "../api/generated";
import { countViewed, isViewed, loadViewed, setViewed } from "./reviewViewed";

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
