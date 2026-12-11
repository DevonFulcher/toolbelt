import { describe, expect, test } from "vitest";
import { branch, pr } from "../testing/fixtures";
import { rowOf } from "./rows";

describe("a row's blockers", () => {
  test("are the loaded status's, and none while it is loading", () => {
    const b = branch(1, "devon/a");
    const loaded = pr({ blockers: ["me", "teammates"] });

    expect(rowOf(b, undefined, loaded, null).blockers).toEqual(["me", "teammates"]);
    expect(rowOf(b, undefined, { load: "loading" }, null).blockers).toEqual([]);
  });
});
