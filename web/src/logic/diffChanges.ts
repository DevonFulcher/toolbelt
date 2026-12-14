// difftastic's changed spans as the changes `@codemirror/merge` draws.
import { Change } from "@codemirror/merge";
import { Text } from "@codemirror/state";
import type { DifftasticFile } from "../api/generated";
import { alignedLines, changedSpansByLine, splitLines, type LineSpan } from "./difftastic";

/**
 * Entries are walked in `aligned_lines` order so the A and B ranges both stay
 * increasing; a side with no line in an entry gets a zero-length range where
 * the other side's change would be inserted.
 */
export function buildChanges(file: DifftasticFile, aText: string, bText: string): Change[] {
  const aLines = splitLines(aText);
  const bLines = splitLines(bText);
  const aDoc = Text.of(aLines);
  const bDoc = Text.of(bLines);
  // difftastic prints no line data for these: the whole file is one side's change.
  if (file.status === "created") return [new Change(0, 0, 0, bDoc.length)];
  if (file.status === "deleted") return [new Change(0, aDoc.length, 0, 0)];
  const lhs = changedSpansByLine(file, "lhs", aLines);
  const rhs = changedSpansByLine(file, "rhs", bLines);
  const changes: Change[] = [];
  let nextA = 0;
  let nextB = 0;
  const range = (lineFrom: number | null, spans: LineSpan[] | undefined, insertAt: number): [number, number] => {
    if (lineFrom === null || !spans) return [insertAt, insertAt];
    if (spans.length === 0) return [lineFrom, lineFrom];
    return [lineFrom + Math.min(...spans.map((s) => s.from)), lineFrom + Math.max(...spans.map((s) => s.to))];
  };
  for (const [l, r] of alignedLines(file)) {
    const aLine = l !== null && l < aDoc.lines ? aDoc.line(l + 1) : null;
    const bLine = r !== null && r < bDoc.lines ? bDoc.line(r + 1) : null;
    const ls = l !== null ? lhs.get(l) : undefined;
    const rs = r !== null ? rhs.get(r) : undefined;
    if (ls || rs) {
      const [fromA, toA] = range(aLine && aLine.from, ls, nextA);
      const [fromB, toB] = range(bLine && bLine.from, rs, nextB);
      changes.push(new Change(fromA, toA, fromB, toB));
    }
    if (aLine) nextA = Math.min(aLine.to + 1, aDoc.length);
    if (bLine) nextB = Math.min(bLine.to + 1, bDoc.length);
  }
  return changes;
}

/**
 * The 0-indexed lines of each side that have no counterpart on the other: a
 * line added or removed whole, which has no change inside it to point at.
 */
export function wholeLines(file: DifftasticFile, aText: string, bText: string): { old: Set<number>; new: Set<number> } {
  if (file.status === "created") return { old: new Set(), new: new Set(splitLines(bText).keys()) };
  if (file.status === "deleted") return { old: new Set(splitLines(aText).keys()), new: new Set() };
  const found = { old: new Set<number>(), new: new Set<number>() };
  for (const [l, r] of alignedLines(file)) {
    if (l !== null && r === null) found.old.add(l);
    if (r !== null && l === null) found.new.add(r);
  }
  return found;
}
