import { describe, expect, test } from "vitest";
import {
  COLUMNS,
  DEFAULT_STATE,
  initialState,
  parseState,
  PRESETS,
  serializeState,
  toggleSort,
  VALUE_FILTERS,
  VIEWS,
  type ViewState,
} from "./viewState";

const state = (overrides: Partial<ViewState> = {}): ViewState => ({ ...DEFAULT_STATE, ...overrides });

describe("the URL state", () => {
  test("round-trips through the query string and omits defaults", () => {
    expect(serializeState(DEFAULT_STATE)).toBe("");
    const full = state({
      view: "table",
      mode: "flat",
      sort: "ci",
      dir: "desc",
      q: "fix login",
      repo: "3",
      pr: "open",
      ci: "failed",
      review: "approved",
      comments: "has comments",
      merge: "conflicts",
      done: "1",
      compact: "1",
    });
    expect(parseState(serializeState(full))).toEqual(full);
    // Direction is only meaningful with a sort column.
    expect(serializeState(state({ dir: "desc" }))).toBe("");
  });

  test("stacked is the default view, so it is the bare URL", () => {
    expect(DEFAULT_STATE.view).toBe("stacked");
    expect(serializeState(state({ view: "stacked" }))).toBe("");
    expect(serializeState(state({ view: "table" }))).toBe("?view=table");
  });

  test("table-only parameters are not written for the card views", () => {
    expect(serializeState(state({ view: "stacked", mode: "flat", compact: "1" }))).toBe("");
    expect(serializeState(state({ view: "table", mode: "flat" }))).toBe("?view=table&mode=flat");
    expect(serializeState(state({ view: "table", compact: "1" }))).toBe("?view=table&compact=1");
  });

  test("the focus root is written only for the views that draw a tree", () => {
    const root = "1:devon/a";
    expect(serializeState(state({ view: "stacked", root }))).toBe("?root=1%3Adevon%2Fa");
    expect(serializeState(state({ view: "table", root }))).toBe("?view=table&root=1%3Adevon%2Fa");
    expect(serializeState(state({ view: "table", mode: "flat", root }))).toBe("?view=table&mode=flat");
    expect(serializeState(state({ view: "aggregate", root }))).toBe("?view=aggregate");
    expect(parseState("?view=stacked&root=1%3Adevon%2Fa").root).toBe(root);
    expect(parseState("?view=stacked").root).toBe("");
  });

  test("ignores unknown sort columns and view names", () => {
    const parsed = parseState("?sort=evil&view=3d&dir=sideways&done=yes&group=x");
    expect(parsed).toEqual(DEFAULT_STATE);
  });

  test("the retired timeline view and its filters are ignored, not an error", () => {
    const parsed = parseState("?view=timeline&kind=review&order=oldest&next=you");
    expect(parsed).toEqual({ ...DEFAULT_STATE, next: "you" });
    expect(serializeState(parsed)).toBe("?next=you");
    expect(VIEWS).toEqual(["stacked", "table", "aggregate", "spend", "agents", "proposals", "review"]);
  });

  test("the review view's revisions and open file are in the URL only on that view", () => {
    const review = state({ view: "review", repo: "3", base: "main", head: "feature", file: "src/a.py" });
    expect(serializeState(review)).toBe("?view=review&repo=3&base=main&head=feature&file=src%2Fa.py");
    expect(parseState(serializeState(review))).toEqual(review);
    expect(serializeState({ ...review, view: "table" })).toBe("?view=table&repo=3");
  });

  test("old links map onto the current views", () => {
    // view=cards and view=grouped are the stacked view, view=priorities the
    // stacked view with the Priorities preset; view=tree|flat the table; group
    // is ignored.
    expect(parseState("?view=cards")).toEqual(state({ view: "stacked" }));
    expect(parseState("?view=cards&group=repo")).toEqual(state({ view: "stacked" }));
    expect(parseState("?view=grouped")).toEqual(state({ view: "stacked" }));
    expect(parseState("?view=priorities")).toEqual(state({ view: "stacked", blockers: "me" }));
    expect(serializeState(parseState("?view=priorities"))).toBe("?blockers=me");
    expect(parseState("?view=tree")).toEqual(state({ view: "table", mode: "tree" }));
    expect(parseState("?view=flat")).toEqual(state({ view: "table", mode: "flat" }));
    // A bare mode or compact (which only the table has) meant the table when
    // the table was the default view.
    expect(parseState("?mode=flat")).toEqual(state({ view: "table", mode: "flat" }));
    expect(parseState("?compact=1")).toEqual(state({ view: "table", compact: "1" }));
    // ...but not next to a view that says otherwise.
    expect(parseState("?view=stacked&mode=flat").view).toBe("stacked");
  });

  test("the Blockers filter is in the URL only on the stacked view, and unknown values are ignored", () => {
    for (const blockers of ["me", "agent", "autonomous", "ci", "teammates", "none"] as const) {
      const stacked = state({ blockers });
      expect(serializeState(stacked)).toBe(`?blockers=${blockers}`);
      expect(parseState(serializeState(stacked))).toEqual(stacked);
    }
    expect(serializeState(state({ view: "table", blockers: "me" }))).toBe("?view=table");
    expect(parseState("?blockers=bogus").blockers).toBe("");
  });

  test("each preset sets a distinct Blockers value", () => {
    expect(PRESETS.map((preset) => preset.label)).toEqual([
      "Priorities",
      "With an agent",
      "Autonomous agent",
      "Waiting on CI",
      "Waiting on teammates",
      "Done",
    ]);
    expect(PRESETS[0].blockers).toBe("me");
    expect(new Set(PRESETS.map((preset) => preset.blockers)).size).toBe(PRESETS.length);
  });

  test("the card views live in the URL", () => {
    for (const view of ["stacked", "table"] as const) {
      expect(parseState(serializeState(state({ view }))).view).toBe(view);
    }
    const full = state({ view: "stacked", q: "auth", next: "you", done: "1", sort: "ci", dir: "desc" });
    expect(parseState(serializeState(full))).toEqual(full);
  });

  test("compact comes from the URL, else from the remembered choice", () => {
    expect(initialState("", null).compact).toBe("");
    expect(initialState("", "1").compact).toBe("1");
    expect(initialState("?view=table&compact=1", null).compact).toBe("1");
    expect(initialState("?view=table", "1").compact).toBe("1");
    expect(initialState("?view=table", "0").compact).toBe("");
  });

  test("the comments, repo and next columns are sortable and filterable", () => {
    for (const column of ["comments", "repo", "next"] as const) {
      expect(COLUMNS).toContain(column);
    }
    expect(VALUE_FILTERS).toEqual(["next", "pr", "ci", "review", "comments", "merge"]);
    expect(parseState("?next=you").next).toBe("you");
  });
});

test("toggleSort starts ascending and flips on the same column", () => {
  let s = toggleSort(state(), "pr");
  expect([s.sort, s.dir]).toEqual(["pr", "asc"]);
  s = toggleSort(s, "pr");
  expect([s.sort, s.dir]).toEqual(["pr", "desc"]);
  s = toggleSort(s, "ci");
  expect([s.sort, s.dir]).toEqual(["ci", "asc"]);
});

describe("the aggregate view's state", () => {
  test("is a view of its own, with a 12 week window by default", () => {
    expect(VIEWS).toContain("aggregate");
    expect(parseState("?view=aggregate")).toMatchObject({ view: "aggregate", weeks: 12 });
    expect(serializeState(state({ view: "aggregate" }))).toBe("?view=aggregate");
  });

  test("carries a non-default window in the URL, and only for that view", () => {
    expect(serializeState(state({ view: "aggregate", weeks: 26 }))).toBe("?view=aggregate&weeks=26");
    expect(parseState("?view=aggregate&weeks=52").weeks).toBe(52);
    expect(parseState("?view=aggregate").weekends).toBe("");
    expect(parseState("?view=aggregate&weekends=exclude").weekends).toBe("exclude");
    expect(parseState("?view=aggregate&weekends=nope").weekends).toBe("");
    expect(serializeState(state({ view: "aggregate", weekends: "exclude" }))).toBe(
      "?view=aggregate&weekends=exclude",
    );
    // Only for the aggregate view.
    expect(serializeState(state({ view: "table", weekends: "exclude" }))).toBe("?view=table");
    // Another view's URL does not keep it.
    expect(serializeState(state({ view: "table", weeks: 26 }))).toBe("?view=table");
  });

  test("ignores a window that is not offered", () => {
    expect(parseState("?view=aggregate&weeks=7").weeks).toBe(12);
    expect(parseState("?view=aggregate&weeks=abc").weeks).toBe(12);
  });
});

describe("the spend view's window", () => {
  test("defaults to 7 days and is written only for the spend view", () => {
    expect(parseState("?view=spend")).toMatchObject({ view: "spend", days: 7 });
    expect(serializeState(state({ view: "spend" }))).toBe("?view=spend");
    expect(serializeState(state({ view: "spend", days: 30 }))).toBe("?view=spend&days=30");
    expect(serializeState(state({ view: "table", days: 30 }))).toBe("?view=table");
  });

  test("reads 1 and 30, and ignores anything else", () => {
    expect(parseState("?view=spend&days=1").days).toBe(1);
    expect(parseState("?view=spend&days=30").days).toBe(30);
    expect(parseState("?view=spend&days=3").days).toBe(7);
    expect(parseState("?view=spend&days=abc").days).toBe(7);
  });
});
