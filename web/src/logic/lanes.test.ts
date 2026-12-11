import { describe, expect, test } from "vitest";
import type { TimelineLane } from "../api/generated";
import { ago, catalog, DAY, HOUR, NOW } from "../testing/fixtures";
import { laneRows } from "./lanes";

const start = NOW - 10 * DAY;
const iso = (ms: number): string => new Date(ms).toISOString();

const lanes: TimelineLane[] = [
  {
    lane: "claim",
    events: [],
    phases: [
      { start: iso(NOW - 4 * DAY), end: iso(NOW - 3 * DAY), kind: "claim_agent_worktree", detail: "me: /w" },
      { start: iso(NOW - HOUR), end: null, kind: "claim_autonomous_ref", detail: "" },
    ],
  },
  {
    lane: "git",
    events: [],
    phases: [{ start: iso(start - DAY), end: iso(start + DAY), kind: "git_conflicting", detail: "" }],
  },
  {
    lane: "agent",
    events: [],
    phases: [{ start: iso(NOW - 2 * DAY), end: iso(NOW - DAY), kind: "agent_succeeded", detail: "fix ci" }],
  },
];

describe("laneRows", () => {
  const rows = laneRows(lanes, catalog, start, NOW, NOW);

  test("lists the lanes in the catalog's order", () => {
    expect(rows.map((r) => r.lane)).toEqual(["git", "agent", "claim"]);
    expect(rows.map((r) => r.lane)).toEqual(
      catalog.lanes.map((l) => l.id).filter((id) => ["git", "agent", "claim"].includes(id)),
    );
  });

  test("scales items on the track's axis and clips what straddles its start", () => {
    const git = rows[0]!.phases[0]!;
    expect(git.x0).toBe(0);
    expect(git.x1).toBeCloseTo(0.1);
    const claim = rows[2]!.phases[0]!;
    expect(claim.x0).toBeCloseTo(0.6);
    expect(claim.x1).toBeCloseTo(0.7);
  });

  test("runs a span with no end to now and marks its tooltip ongoing", () => {
    const open = rows[2]!.phases[1]!;
    expect(open.x1).toBe(1);
    expect(open.tip).toMatchObject({ type: "phase", ongoing: true });
  });

  test("marks Jira history clipped before the track starts", () => {
    const [jira] = laneRows(
      [
        {
          lane: "jira",
          events: [
            { t: iso(start - DAY), kind: "jira_history_truncated", detail: "older history" },
          ],
          phases: [
            { start: iso(start - DAY), end: null, kind: "jira_status", detail: "In Review" },
          ],
        },
      ],
      catalog,
      start,
      NOW,
      NOW,
    );

    expect(jira?.label).toBe("Jira status");
    expect(jira?.clipped).toBe(true);
    expect(jira?.phases[0]?.tip).toMatchObject({
      type: "phase",
      label: "Jira status: In Review",
    });
  });

  test("takes tone and wording from the catalog", () => {
    const run = rows[1]!.phases[0]!;
    expect(run.tone).toBe(catalog.lane_phases.agent_succeeded.tone);
    expect(run.title).toBe(catalog.lane_phases.agent_succeeded.label);
    expect(ago(DAY)).toBeTruthy();
  });

  test("draws no row for a lane that only has events", () => {
    const only = laneRows(
      [{ lane: "slack", events: [{ t: iso(NOW - DAY), kind: "slack_post", detail: "Pat" }], phases: [] }],
      catalog,
      start,
      NOW,
      NOW,
    );
    expect(only).toEqual([]);
  });
});
