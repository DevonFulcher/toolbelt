// The geometry of a card's timeline: one uniform row per lane on a single
// time axis that runs from when the task started (when known; else from the
// PR's creation or the earliest lane item) to now (or to the PR's merge/close),
// with axis ticks, an end cap whose tooltip lists each lane's current state,
// hover tooltips and the legend.
//
// Everything the rows draw (glyphs, labels, tones, the legend) comes from the
// catalog the server sends, so a lane's state cannot exist without a timeline
// representation and the legend cannot drift from what is drawn. Pure
// functions; the components draw their result.
import type { Catalog, LaneEventKind, LanePhaseKind, LaneState, PrState, TimelineLane } from "../api/generated";
import { laneLegend, type LaneLegend } from "./lanes";
import { DAY, formatAbsolute, formatAge, formatSpan, HOUR, MINUTE, relative } from "./format";

/**
 * What the axis is drawn from: when the task started (`null`: not recorded),
 * a PR's creation and end (`null`: no PR, no history, or still open), the PR's
 * state and the lanes' history. A track needs a start, a creation time or a
 * lane item to be drawn.
 */
export interface Track {
  /** When the task started (the branch was created); null when unknown. */
  started: string | null;
  created: string | null;
  /** When it was merged/closed; null while open. */
  ended: string | null;
  state: PrState;
  lanes: readonly TimelineLane[];
}

/**
 * The ms a track begins at: the earliest of the task's start, the PR's
 * creation and the earliest lane item (the recorded start can be later than
 * reality, e.g. a branch registered after its first commits). `null` when
 * there is nothing to anchor a track to.
 */
export function trackStart(track: Pick<Track, "started" | "created" | "lanes">): number | null {
  const times = [
    track.started,
    track.created,
    ...track.lanes.flatMap((lane) => [...lane.phases.map((p) => p.start), ...lane.events.map((e) => e.t)]),
  ]
    .filter((t): t is string => typeof t === "string")
    .map((t) => Date.parse(t));
  return times.length ? Math.min(...times) : null;
}

// ---- axis ---------------------------------------------------------------------------

const TICK_STEPS = [
  5 * MINUTE,
  15 * MINUTE,
  HOUR,
  6 * HOUR,
  DAY,
  3 * DAY,
  7 * DAY,
  14 * DAY,
  28 * DAY,
];

export interface Tick {
  x: number;
  label: string;
}

/**
 * Axis ticks at "nice" intervals back from the end, labelled with their age.
 * Ticks too near either end (where the end labels are) are dropped.
 */
export function axisTicks(start: number, end: number, now: number, maxTicks = 6): Tick[] {
  const span = end - start;
  const step = TICK_STEPS.find((s) => span / s <= maxTicks) ?? TICK_STEPS[TICK_STEPS.length - 1];
  const ticks: Tick[] = [];
  for (let t = end - step; t > start; t -= step) {
    const x = (t - start) / span;
    if (x > 0.06 && x < 0.94) ticks.push({ x, label: formatAge((now - t) / 1000) });
  }
  return ticks.reverse();
}

// ---- track layout ---------------------------------------------------------------------

/** What a hover tooltip is built from (see `tooltipContent`). */
export type Tip =
  | {
      type: "event";
      kind: LaneEventKind;
      label: string;
      detail: string;
      ms: number;
    }
  /** The track's end cap: each lane's current state at that moment. */
  | { type: "state"; title: string; ms: number; items: string[] }
  | {
      type: "phase";
      kind: LanePhaseKind;
      label: string;
      legend: string;
      t0: number;
      t1: number;
      ongoing: boolean;
    };

export interface TrackLayout {
  start: number;
  end: number;
  span: number;
  ended: boolean;
  /** 1 (the right end) while the PR is open, else null. */
  now: number | null;
  startLabel: string;
  /** How the PR ended (null while open). */
  endKind: "merged" | "closed" | null;
  endLabel: string;
  ticks: Tick[];
}

/**
 * Lays out the axis of a track: it runs from `trackStart` to the PR's end
 * (merged or closed) or to `now`.
 */
export function trackLayout(track: Track, now: number): TrackLayout {
  const start = trackStart(track);
  if (start === null) throw new Error("timeline: a track needs a task start, a PR creation time or a lane item");
  const endMs = track.ended ? Date.parse(track.ended) : null;
  const ended = endMs !== null;
  const end = endMs !== null ? Math.max(endMs, start) : Math.max(now, start);
  const span = Math.max(end - start, MINUTE);
  const age = (ms: number): string => `${formatAge((now - ms) / 1000)} ago`;
  const endKind = ended ? (track.state === "closed" ? "closed" : "merged") : null;
  return {
    start,
    end,
    span,
    ended,
    now: ended ? null : 1,
    startLabel: `started ${age(start)}`,
    endKind,
    endLabel: endKind ? `${endKind} ${age(end)}` : "now",
    ticks: axisTicks(start, end, now),
  };
}

// ---- current state ---------------------------------------------------------------------------

/**
 * Each lane's current state as "<lane label>: <state label>", in the
 * catalog's lane order (an unknown lane throws).
 */
export function nowStates(states: readonly LaneState[], catalog: Catalog): string[] {
  const order = new Map(catalog.lanes.map((lane, index) => [lane.id, index]));
  return states
    .map((state, seq) => {
      const index = order.get(state.lane);
      if (index === undefined) throw new Error(`timeline: no catalog entry for lane "${state.lane}"`);
      return { index, seq, text: `${catalog.lanes[index].label}: ${state.label}` };
    })
    .sort((a, b) => a.index - b.index || a.seq - b.seq)
    .map((state) => state.text);
}

/**
 * The tooltip of the track's end cap (the "now" line, or the end of a
 * merged/closed PR): each lane's current state, one line per lane.
 */
export function endTip(layout: Pick<TrackLayout, "endKind" | "end">, items: string[]): Extract<Tip, { type: "state" }> {
  return {
    type: "state",
    title: layout.endKind === null ? "Now" : layout.endKind === "merged" ? "Merged" : "Closed",
    ms: layout.end,
    items,
  };
}

// ---- tooltips -------------------------------------------------------------------------------

export interface TooltipContent {
  title: string;
  subtitle: string;
  rows: [string, string][];
  items: string[];
}

/**
 * What a marker's / span's tooltip says, with the absolute time (viewer's
 * timezone) and the relative one.
 */
export function tooltipContent(
  tip: Tip,
  now: number,
  options: { timeZone?: string } = {},
): TooltipContent {
  const abs = (ms: number): string => formatAbsolute(ms, options);
  const both = (ms: number): string => `${abs(ms)} (${relative(ms, now)})`;
  if (tip.type === "event") {
    return {
      title: tip.label,
      subtitle: tip.detail && tip.detail !== tip.label ? tip.detail : "",
      rows: [
        ["When", abs(tip.ms)],
        ["Ago", relative(tip.ms, now)],
      ],
      items: [],
    };
  }
  if (tip.type === "state") {
    return {
      title: tip.title,
      subtitle: "",
      rows: [
        ["When", abs(tip.ms)],
        ["Ago", relative(tip.ms, now)],
      ],
      items: tip.items,
    };
  }
  return {
    title: tip.label,
    subtitle: tip.legend,
    rows: [
      ["From", both(tip.t0)],
      ["To", tip.ongoing ? "now" : both(tip.t1)],
      ["Duration", formatSpan((tip.t1 - tip.t0) / 1000)],
    ],
    items: [],
  };
}

export interface Rect {
  left: number;
  right: number;
  top: number;
  bottom: number;
}

/**
 * Where to put a tooltip of `size` next to `anchor` (a viewport rect), below
 * it when it fits (else above), centred and clamped to the viewport.
 */
export function positionTip(
  anchor: Rect,
  size: { width: number; height: number },
  viewport: { width: number; height: number },
  gap = 8,
): { left: number; top: number; placement: "below" | "above" } {
  const margin = 4;
  const centre = (anchor.left + anchor.right) / 2;
  let left = centre - size.width / 2;
  left = Math.min(left, viewport.width - size.width - margin);
  left = Math.max(left, margin);
  const below = anchor.bottom + gap;
  const above = anchor.top - gap - size.height;
  let top = below;
  let placement: "below" | "above" = "below";
  if (below + size.height > viewport.height - margin && above >= margin) {
    top = above;
    placement = "above";
  }
  top = Math.max(margin, Math.min(top, viewport.height - size.height - margin));
  return { left, top, placement };
}

// ---- legend ----------------------------------------------------------------------------------

export interface LegendModel {
  notRepresented: Catalog["not_represented"];
  lanes: LaneLegend[];
}

/** Everything the rows and the end-cap tooltip can show, from the catalog. */
export function legendModel(catalog: Catalog): LegendModel {
  return { notRepresented: catalog.not_represented, lanes: laneLegend(catalog) };
}
