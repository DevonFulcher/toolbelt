// Which rows show, in what order and at what depth, for each view; pure
// functions over `Row`s (see rows.ts).
//
//   table    the stack table, as a tree or flat (`mode=flat`);
//   stacked  cards by repo, then stack, in tree order, drawn with rails to
//            their parents; a branch the filters leave out (and a finished
//            ancestor of a card) stays in place as a slim stub.
import { capEntries, foldEntries, focusedRows } from "./focus";
import type { Row } from "./rows";
import { type Column, type ViewState, VALUE_FILTERS } from "./viewState";

export interface Entry {
  id: string;
  depth: number;
  /** Left out by the filters, or a finished ancestor: drawn as a slim stub, not a card. */
  context: boolean;
  /**
   * Set by `capEntries` on an entry at the depth cap with branches below it
   * that are not shown: how many more levels, and how many branches.
   */
  hidden?: { levels: number; branches: number };
  /**
   * Set by `foldEntries` on an entry the user collapsed: how many descendants
   * are not shown under it (0 for a leaf). It is drawn as a `Stub`.
   */
  folded?: { branches: number };
}

const NOTHING_FOLDED: ReadonlySet<string> = new Set();

export interface Section {
  key: string;
  label: string;
  tone: string;
  meaning: string;
  entries: Entry[];
}

// ---- ordering -----------------------------------------------------------------

const NUMBER = /^-?\d+(\.\d+)?$/;

/**
 * Compares two sort keys ascending: numerically when both are numbers, else
 * as natural-order text ("ABC-9" before "ABC-10").
 */
export function compareKeys(a: string, b: string): number {
  if (NUMBER.test(a) && NUMBER.test(b)) return Number(a) - Number(b);
  return a.localeCompare(b, "en", { numeric: true, sensitivity: "base" });
}

/**
 * Rows with no value for the sort column always go last, in both directions;
 * ties keep the server's order.
 */
function rowComparator(state: ViewState): (a: Row, b: Row) => number {
  const sign = state.dir === "desc" ? -1 : 1;
  const column: Column | "" = state.sort;
  return (a, b) => {
    if (column) {
      const ka = a.cells[column]?.sort ?? "";
      const kb = b.cells[column]?.sort ?? "";
      if (ka === "" && kb !== "") return 1;
      if (kb === "" && ka !== "") return -1;
      if (ka !== "" && kb !== "") {
        const result = compareKeys(ka, kb);
        if (result !== 0) return sign * result;
      }
    }
    return a.order - b.order;
  };
}

// ---- filtering ----------------------------------------------------------------

/** Whether a row is in the repo chosen in the repo filter (all, if none). */
export function inScope(row: Row, state: ViewState): boolean {
  return !state.repo || row.repo === state.repo;
}

/**
 * The Blockers filter is the Stacked view's own (it has the presets): the other
 * views ignore it, so a value left in the state cannot hide rows there.
 */
function blockersFilter(state: ViewState): ViewState["blockers"] {
  return state.view === "stacked" ? state.blockers : "";
}

/** Whether a row passes the Blockers filter: it is blocked on that kind, or ("none") it is done. */
function blockedOn(row: Row, filter: ViewState["blockers"]): boolean {
  if (filter === "") return true;
  if (filter === "none") return row.cells.next?.value === "none";
  return row.blockers.includes(filter);
}

/**
 * A merged/closed branch ("done": its next action's who is "none") is hidden
 * unless the Include done toggle is on or the Next filter asks for done
 * branches.
 */
export function hiddenAsDone(row: Row, state: ViewState): boolean {
  if (state.done === "1" || state.next === "none" || blockersFilter(state) === "none") return false;
  return row.cells.next?.value === "none";
}

/**
 * Whether a row passes the repo, done, text and per-column filters. Every
 * whitespace-separated term of the text filter must appear.
 */
export function matches(row: Row, state: ViewState): boolean {
  if (!inScope(row, state) || hiddenAsDone(row, state)) return false;
  for (const key of VALUE_FILTERS) {
    if (state[key] && (row.cells[key]?.value ?? "") !== state[key]) return false;
  }
  if (!blockedOn(row, blockersFilter(state))) return false;
  const haystack = row.search.toLowerCase();
  return state.q
    .toLowerCase()
    .split(/\s+/)
    .filter(Boolean)
    .every((term) => haystack.includes(term.replace(/^#/, "")));
}

// ---- layouts --------------------------------------------------------------------

/**
 * The rows to show, in order. Flat table: the matching rows, sorted. Tree
 * (the table's tree mode and the stacked cards): the same rows plus their
 * ancestors (kept for context, flagged `context`; in the stacked view also
 * every other unfinished branch of a stack that has a matching row), depth-first, with the sort
 * applied among siblings; each repo's rows stay together, and the repos
 * themselves are in server (name) order, or by the Repo column when it is
 * the sort. Rows whose parent is missing become roots; cycles do not hang.
 * With a focus root (`state.root`, when it names a row) only its subtree is
 * laid out, so depth counts from it; the flat table ignores it.
 */
export function layout(allRows: Row[], state: ViewState): Entry[] {
  const compare = rowComparator(state);
  if (state.view === "table" && state.mode === "flat") {
    return allRows
      .filter((row) => matches(row, state))
      .sort(compare)
      .map((row) => ({ id: row.id, depth: 0, context: false }));
  }

  const rows = focusedRows(allRows, state.root);
  const byId = new Map(rows.map((row) => [row.id, row]));
  const matched = new Set<string>();
  const keep = new Set<string>();
  for (const row of rows) {
    if (!matches(row, state)) continue;
    matched.add(row.id);
    for (let r: Row | undefined = row; r && !keep.has(r.id); r = r.parent ? byId.get(r.parent) : undefined) {
      keep.add(r.id);
    }
  }
  if (state.view === "stacked") {
    // Every branch the filters leave out stays in its stack as a stub (except
    // the finished ones, which the Include done toggle governs), but only in
    // a stack with a card to show: a stack with none is left out whole.
    const rootOf = (row: Row): string => {
      const seen = new Set<string>([row.id]);
      let r = row;
      for (let p = r.parent ? byId.get(r.parent) : undefined; p && !seen.has(p.id); p = r.parent ? byId.get(r.parent) : undefined) {
        seen.add(p.id);
        r = p;
      }
      return r.id;
    };
    const shownStacks = new Set<string>([...matched].map((id) => rootOf(byId.get(id) as Row)));
    for (const row of rows) {
      if (keep.has(row.id) || !inScope(row, state) || hiddenAsDone(row, state)) continue;
      if (!shownStacks.has(rootOf(row))) continue;
      for (let r: Row | undefined = row; r && !keep.has(r.id); r = r.parent ? byId.get(r.parent) : undefined) {
        keep.add(r.id);
      }
    }
  }

  const children = new Map<string, Row[]>();
  const rootsByRepo = new Map<string, Row[]>();
  for (const row of rows) {
    if (!keep.has(row.id)) continue;
    if (row.parent && row.parent !== row.id && byId.has(row.parent)) {
      const siblings = children.get(row.parent) ?? [];
      siblings.push(row);
      children.set(row.parent, siblings);
    } else {
      const roots = rootsByRepo.get(row.repo) ?? [];
      roots.push(row);
      rootsByRepo.set(row.repo, roots);
    }
  }

  // Repos in the server's order (the first row of each), or by the Repo
  // column when that is the sort.
  const repoGroups = [...rootsByRepo.values()].sort((a, b) => {
    if (state.sort === "repo") return compare(a[0], b[0]);
    return a[0].order - b[0].order;
  });

  const out: Entry[] = [];
  const visit = (row: Row, depth: number): void => {
    out.push({ id: row.id, depth, context: !matched.has(row.id) });
    for (const child of [...(children.get(row.id) ?? [])].sort(compare)) {
      visit(child, depth + 1);
    }
  };
  for (const group of repoGroups) {
    for (const row of [...group].sort(compare)) visit(row, 0);
  }
  if (state.view === "table") {
    // A finished ancestor is context in card views, but the table's
    // Include done toggle should also govern its tree rows.
    return out.filter((entry) => !entry.context || !hiddenAsDone(byId.get(entry.id) as Row, state));
  }
  return out;
}

// ---- card views --------------------------------------------------------------------

/**
 * The sections of who a task in flight is waiting on, in order, keyed by the
 * Next cell's value (who the branch is waiting on): "needs my action first".
 * The aggregate view's labels come from here.
 */
export const NEXT_SECTIONS = [
  {
    key: "you",
    label: "Needs me",
    tone: "you",
    meaning: "Your move: fix, resolve, publish, request review or merge.",
  },
  {
    key: "agent",
    label: "With an agent",
    tone: "agent",
    meaning: "An agent session (or a person) has claimed it and is working on it.",
  },
  {
    key: "auto",
    label: "Autonomous agent",
    tone: "auto",
    meaning: "One of toolbelt's autonomous agents is working on it: nothing for you to do yet.",
  },
  {
    key: "ci",
    label: "Waiting on CI",
    tone: "ci",
    meaning: "Checks are running; nothing to do until they finish.",
  },
  {
    key: "others",
    label: "Waiting on others / team",
    tone: "others",
    meaning: "A reviewer, or a parent PR that is waiting on one, has the ball.",
  },
  {
    key: "none",
    label: "Done",
    tone: "none",
    meaning: "Merged or closed.",
  },
  {
    key: "loading",
    label: "Loading",
    tone: "loading",
    meaning: "Status not fetched yet.",
  },
] as const;

/**
 * The stacked view: one section per repo (in the tree layout's order), with
 * the stack's finished/filtered-out ancestors as context entries. It shows
 * the focus root's subtree (when set), down to the depth cap.
 */
export function stackedLayout(
  rows: Row[],
  state: ViewState,
  folded: ReadonlySet<string> = NOTHING_FOLDED,
): Section[] {
  const byId = new Map(rows.map((row) => [row.id, row]));
  const sections: Section[] = [];
  for (const entry of capEntries(foldEntries(layout(rows, { ...state, view: "stacked" }), folded))) {
    const row = byId.get(entry.id);
    if (!row) continue;
    let section = sections[sections.length - 1];
    if (!section || section.key !== `repo:${row.repo}`) {
      section = {
        key: `repo:${row.repo}`,
        label: row.repoName || row.repo,
        tone: "",
        meaning: "",
        entries: [],
      };
      sections.push(section);
    }
    section.entries.push(entry);
  }
  return sections;
}

export type RailKind = "line" | "tee" | "corner";
export interface RailSegment {
  col: number;
  kind: RailKind;
}

/**
 * The rails of the stacked view: for each entry (`depth`) in depth-first
 * order, the vertical/elbow segments drawn left of it: column `c` belongs to
 * the entry's ancestor (or itself) at depth `c + 1`. `line`: that ancestor
 * has later siblings, so the line passes through; `tee`: the entry itself,
 * with later siblings; `corner`: the entry itself, the last of its siblings.
 */
export function railGuides(entries: { depth: number }[]): RailSegment[][] {
  const later = new Map<number, boolean>();
  const hasLater = (index: number): boolean => {
    let found = later.get(index);
    if (found === undefined) {
      const depth = entries[index].depth;
      found = false;
      for (let j = index + 1; j < entries.length; j += 1) {
        if (entries[j].depth < depth) break;
        if (entries[j].depth === depth) {
          found = true;
          break;
        }
      }
      later.set(index, found);
    }
    return found;
  };
  const path: number[] = [];
  return entries.map((entry, index) => {
    path[entry.depth] = index;
    const segments: RailSegment[] = [];
    for (let col = 0; col < entry.depth; col += 1) {
      const more = hasLater(path[col + 1]);
      if (col === entry.depth - 1) segments.push({ col, kind: more ? "tee" : "corner" });
      else if (more) segments.push({ col, kind: "line" });
    }
    return segments;
  });
}
