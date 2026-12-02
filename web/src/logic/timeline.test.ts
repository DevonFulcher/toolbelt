import { describe, expect, test } from "vitest";
import type { LaneState, TimelineLane } from "../api/generated";
import { ago, catalog, DAY, HOUR, laneState, MIN, NOW } from "../testing/fixtures";
import { formatAbsolute, formatAge, formatSpan } from "./format";
import { endTip, legendModel, nowStates, positionTip, tooltipContent, trackLayout, trackStart, type Track } from "./timeline";

const lane = (id: TimelineLane["lane"], agoMs: number): TimelineLane => ({
  lane: id,
  events: [{ t: ago(agoMs), kind: "review_requested", detail: "sam" }],
  phases: [],
});

function track(startedAgoMs: number | null, extra: Partial<Track> = {}): Track {
  return {
    started: startedAgoMs === null ? null : ago(startedAgoMs),
    created: null,
    ended: null,
    state: "open",
    lanes: [],
    ...extra,
  };
}

const layout = (t: Track) => trackLayout(t, NOW);
const near = (actual: number, expected: number, eps = 1e-9) =>
  expect(Math.abs(actual - expected)).toBeLessThan(eps);

describe("track layout", () => {
  test("an open PR's track runs from the start to now", () => {
    const l = layout(track(10 * DAY));

    expect(l.start).toBe(NOW - 10 * DAY);
    expect(l.end).toBe(NOW);
    expect(l.startLabel).toBe("started 10d ago");
    expect(l.endLabel).toBe("now");
    expect(l.now).toBe(1);
    expect(l.ended).toBe(false);
    expect(l.endKind).toBeNull();
  });

  test("a merged PR's track ends at the merge, with no now line", () => {
    const l = layout(track(10 * DAY, { state: "merged", ended: ago(2 * DAY) }));

    expect(l.endLabel).toBe("merged 2d ago");
    expect(l.startLabel).toBe("started 10d ago");
    expect(l.now).toBeNull();
    expect(l.endKind).toBe("merged");
    near(l.span, 8 * DAY);
  });

  test("a closed PR is labelled closed", () => {
    const l = layout(track(10 * DAY, { state: "closed", ended: ago(DAY) }));

    expect(l.endKind).toBe("closed");
    expect(l.endLabel).toBe("closed 1d ago");
  });

  test("a very short track still lays out: minutes, and a zero-length span", () => {
    const short = layout(track(3 * MIN));
    expect(short.startLabel).toBe("started 3m ago");
    expect(short.ticks.every((tick) => tick.x > 0 && tick.x < 1)).toBe(true);

    // Started this very instant: the span is floored, nothing is NaN.
    const instant = layout(track(0));
    expect(instant.startLabel).toBe("started <1m ago");
    expect(instant.span).toBe(MIN);
  });

  test("a very long track labels its age in weeks and keeps ticks off the ends", () => {
    const l = layout(track(45 * DAY));

    expect(l.startLabel).toBe("started 6w ago");
    expect(l.ticks.length).toBeGreaterThanOrEqual(2);
    expect(l.ticks.length).toBeLessThanOrEqual(6);
    expect(l.ticks.every((tick) => tick.x > 0.06 && tick.x < 0.94)).toBe(true);
    const xs = l.ticks.map((tick) => tick.x);
    expect(xs).toEqual([...xs].sort((a, b) => a - b));
  });

  test("a track without anything to anchor it cannot be laid out", () => {
    expect(trackStart(track(null))).toBeNull();
    expect(() => layout(track(null))).toThrow(/needs a task start/);
  });
});

describe("where a track starts", () => {
  test("it is the earliest of the task's start, the PR's creation and the earliest lane item", () => {
    const base = track(5 * DAY, { created: ago(4 * DAY), lanes: [lane("review", 3 * DAY)] });
    expect(trackStart(base)).toBe(NOW - 5 * DAY);

    expect(trackStart({ ...base, created: ago(8 * DAY) })).toBe(NOW - 8 * DAY);
    expect(trackStart({ ...base, lanes: [lane("review", 3 * DAY), lane("slack", 9 * DAY)] })).toBe(NOW - 9 * DAY);
    expect(trackStart({ ...base, started: null, created: null })).toBe(NOW - 3 * DAY);
  });

  test("a lane's span counts by its start", () => {
    const spans: TimelineLane = {
      lane: "ci",
      events: [],
      phases: [{ start: ago(6 * DAY), end: ago(5 * DAY), kind: "ci_running", detail: "" }],
    };

    expect(trackStart(track(null, { lanes: [spans] }))).toBe(NOW - 6 * DAY);
  });
});

describe("now states", () => {
  const states: LaneState[] = [
    laneState("next", "next_wait_ci", "Waiting on CI"),
    laneState("ci", "ci_running"),
    laneState("pr", "pr_open"),
    laneState("agent", "agent_none"),
  ];

  test("list each lane as its label and state, in the catalog's lane order", () => {
    expect(nowStates(states, catalog)).toEqual([
      "Next: Waiting on CI",
      "PR: Open",
      "CI: Waiting on CI",
      "Agent runs: No run",
    ]);
  });

  test("a state of a lane the catalog does not know is an error, not a blank", () => {
    const odd = [{ lane: "mystery", kind: "ci_running", label: "x", detail: "" }] as unknown as LaneState[];
    expect(() => nowStates(odd, catalog)).toThrow(/no catalog entry for lane "mystery"/);
  });

  test("are the end cap's tooltip, titled by how the PR ended", () => {
    const items = nowStates(states, catalog);

    expect(endTip({ endKind: null, end: NOW }, items)).toEqual({ type: "state", title: "Now", ms: NOW, items });
    expect(endTip({ endKind: "merged", end: NOW }, items).title).toBe("Merged");
    expect(endTip({ endKind: "closed", end: NOW }, items).title).toBe("Closed");
    expect(tooltipContent(endTip({ endKind: null, end: NOW }, items), NOW).items).toEqual(items);
  });
});

describe("time formatting", () => {
  test("spans read as the two largest units; absolute times as a local date", () => {
    expect(formatSpan(30)).toBe("<1m");
    expect(formatSpan(5 * 60)).toBe("5m");
    expect(formatSpan(3 * 3600 + 12 * 60)).toBe("3h 12m");
    expect(formatSpan(3600)).toBe("1h");
    expect(formatSpan(2 * 86400 + 4 * 3600 + 59)).toBe("2d 4h");
    expect(formatSpan(23 * 86400)).toBe("3w 2d");
    expect(formatAbsolute(Date.parse("2026-10-08T15:42:00Z"), { timeZone: "UTC" })).toBe("Oct 8, 2026, 3:42 PM");
    expect(formatAbsolute(Date.parse("2026-10-08T15:42:00Z"), { timeZone: "America/Chicago" })).toBe(
      "Oct 8, 2026, 10:42 AM",
    );
  });

  test("ages match the server's compact ages", () => {
    expect(formatAge(30)).toBe("<1m");
    expect(formatAge(300)).toBe("5m");
    expect(formatAge(3 * 3600)).toBe("3h");
    expect(formatAge(23 * 3600)).toBe("23h");
    expect(formatAge(86400)).toBe("1d");
    expect(formatAge(13 * 86400)).toBe("13d");
    expect(formatAge(14 * 86400)).toBe("2w");
    expect(formatAge(75 * 86400)).toBe("10w");
    expect(formatAge(-5)).toBe("<1m");
  });
});

describe("tooltips", () => {
  test("an event tooltip has kind, detail, absolute and relative time", () => {
    const content = tooltipContent(
      {
        type: "event",
        kind: "review_approved",
        label: "approved",
        detail: "sam",
        ms: NOW - (2 * DAY + 4 * HOUR),
      },
      NOW,
      { timeZone: "UTC" },
    );

    expect(content.title).toBe("approved");
    expect(content.subtitle).toBe("sam");
    expect(content.rows).toEqual([
      ["When", "Oct 18, 2026, 8:00 AM"],
      ["Ago", "2d 4h ago"],
    ]);
  });

  test("a phase tooltip has its start, end and duration", () => {
    const phase = {
      type: "phase",
      kind: "ci_failed",
      label: "CI failed",
      legend: "the legend",
      t0: NOW - 8 * DAY,
      t1: NOW - 6 * DAY,
      ongoing: false,
    } as const;

    const content = tooltipContent(phase, NOW, { timeZone: "UTC" });

    expect(content.title).toBe("CI failed");
    expect(content.subtitle).toBe("the legend");
    expect(content.rows.map(([k]) => k)).toEqual(["From", "To", "Duration"]);
    expect(content.rows[2][1]).toBe("2d");
    expect(content.rows[1][1]).toMatch(/\(6d ago\)$/);
    // A span running to now says so.
    expect(tooltipContent({ ...phase, t1: NOW, ongoing: true }, NOW).rows[1][1]).toBe("now");
  });

  test("are placed below, flipped above at the bottom, clamped sideways", () => {
    const size = { width: 200, height: 100 };
    const viewport = { width: 800, height: 600 };
    const rect = (left: number, top: number) => ({ left, right: left + 10, top, bottom: top + 10 });

    const below = positionTip(rect(300, 100), size, viewport);
    expect(below.placement).toBe("below");
    expect(below.top).toBe(118);
    expect(below.left).toBe(205);

    const above = positionTip(rect(300, 560), size, viewport);
    expect(above.placement).toBe("above");
    expect(above.top).toBe(560 - 8 - 100);

    expect(positionTip(rect(0, 100), size, viewport).left).toBe(4);
    expect(positionTip(rect(795, 100), size, viewport).left).toBe(800 - 200 - 4);
  });
});

describe("the legend", () => {
  test("lists each lane that has a row with its markers and spans, and what is not shown", () => {
    const model = legendModel(catalog);

    expect(model.lanes.map((l) => l.lane)).toEqual(catalog.lanes.filter((l) => l.recorded).map((l) => l.id));
    expect(model.lanes.map((l) => l.label)).toContain("PR");
    expect(model.lanes.map((l) => l.label)).toContain("CI");
    const pr = model.lanes.find((l) => l.lane === "pr")!;
    expect(pr.events.map((e) => e.kind)).toContain("pr_merged");
    expect(pr.phases.map((p) => p.kind)).toEqual(["pr_working", "pr_draft", "pr_open", "pr_merged", "pr_closed"]);
    expect(model.notRepresented).toBe(catalog.not_represented);
  });

  test("leaves out the resting states, which are drawn as nothing", () => {
    const kinds = legendModel(catalog).lanes.flatMap((l) => l.phases.map((p) => p.kind));

    for (const spec of catalog.lanes) {
      for (const resting of spec.resting) expect(kinds, resting).not.toContain(resting);
    }
  });

  test("has no entry for a lane that has no row (Next, Other tasks)", () => {
    const lanes = legendModel(catalog).lanes.map((l) => l.lane);

    expect(lanes).not.toContain("next");
    expect(lanes).not.toContain("siblings");
  });

  test("every lane's kinds exist in the catalog's vocabulary", () => {
    for (const spec of catalog.lanes) {
      for (const kind of spec.events) expect(catalog.lane_events[kind], kind).toBeTruthy();
      for (const kind of [...spec.phases, ...spec.resting]) expect(catalog.lane_phases[kind], kind).toBeTruthy();
    }
  });
});
