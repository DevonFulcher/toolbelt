import { describe, expect, test } from "vitest";
import type { Aggregate } from "../api/generated";
import { aggregate } from "../testing/aggregateFixtures";
import { catalog } from "../testing/fixtures";
import { laneLayers, NO_ACTIVITY } from "./aggregateLanes";

const base = aggregate();
const withLanes = (lanes: Aggregate["lanes"]): Aggregate => ({ ...base, lanes });

describe("laneLayers", () => {
  test("leaves out lanes that recorded nothing", () => {
    const data = withLanes([
      { lane: "git", events: [], phases: [{ kind: "git_conflicting", share: [0, 0, null, 0], count: [0, 0, 0, 0] }] },
      { lane: "slack", events: [{ kind: "slack_post", times: [] }], phases: [] },
    ]);

    expect(laneLayers(data, catalog)).toEqual([]);
  });

  test("stacks a lane's spans over the rest of the tasks in flight", () => {
    const data = withLanes([
      { lane: "git", events: [], phases: [{ kind: "git_conflicting", share: [0.5, 0.25, null, 0], count: [1, 1, 0, 0] }] },
    ]);

    const [layer] = laneLayers(data, catalog);

    expect(layer?.label).toBe("Merge");
    expect(layer?.styles.map((s) => s.key)).toEqual(["git_conflicting", NO_ACTIVITY]);
    expect(layer?.styles[0]?.label).toBe(catalog.lane_phases.git_conflicting.label);
    // inflight is [2, 4, 0, 10] in the fixture.
    expect(layer?.shares[1]).toEqual([0.5, 0.75, null, 1]);
    expect(layer?.counts[1]).toEqual([1, 3, 0, 10]);
  });

  test("draws the PR, review and consolidated CI lanes like any other, with the catalog's labels and colours", () => {
    const data = withLanes([
      {
        lane: "ci",
        events: [],
        phases: [
          { kind: "ci_running", share: [0.5, 0, null, 0], count: [1, 0, 0, 0] },
          { kind: "ci_failed", share: [0, 0.25, null, 0], count: [0, 1, 0, 0] },
          { kind: "ci_success", share: [0, 0, null, 0], count: [0, 0, 0, 0] },
        ],
      },
      {
        lane: "review",
        events: [{ kind: "review_approved", times: ["2026-10-05T09:00:00Z"] }],
        phases: [{ kind: "review_is_approved", share: [0, 0.5, null, 0], count: [0, 2, 0, 0] }],
      },
      { lane: "pr", events: [{ kind: "pr_merged", times: ["2026-10-06T09:00:00Z"] }], phases: [] },
    ]);

    const layers = laneLayers(data, catalog);

    expect(layers.map((l) => l.label)).toEqual(["CI", "Review", "PR"]);
    // Only the kinds that were on a task are drawn, then the tasks with nothing.
    expect(layers[0]?.styles.map((s) => s.key)).toEqual(["ci_running", "ci_failed", NO_ACTIVITY]);
    expect(layers[0]?.styles.map((s) => s.tone).slice(0, 2)).toEqual([
      catalog.lane_phases.ci_running.tone,
      catalog.lane_phases.ci_failed.tone,
    ]);
    expect(layers[1]?.events).toEqual([
      { kind: "review_approved", label: catalog.lane_events.review_approved.label, count: 1 },
    ]);
    expect(layers[2]?.events[0]?.label).toBe(catalog.lane_events.pr_merged.label);
  });

  test("counts a lane's markers in the window", () => {
    const data = withLanes([
      { lane: "slack", events: [{ kind: "slack_post", times: ["2026-10-05T09:00:00Z", "2026-10-06T09:00:00Z"] }], phases: [] },
    ]);

    const [layer] = laneLayers(data, catalog);

    expect(layer?.events).toEqual([{ kind: "slack_post", label: catalog.lane_events.slack_post.label, count: 2 }]);
  });

  test("keeps project-defined Jira statuses separate in analytics", () => {
    const data = withLanes([
      {
        lane: "jira",
        events: [],
        phases: [
          { kind: "jira_status", state: "Backlog", share: [0.5, 0, null, 0], count: [1, 0, 0, 0] },
          { kind: "jira_status", state: "In Review", share: [0, 0.25, null, 0], count: [0, 1, 0, 0] },
        ],
      },
    ]);

    const [layer] = laneLayers(data, catalog);

    expect(layer?.styles.map((style) => style.label)).toEqual([
      "Backlog",
      "In Review",
      "No jira status activity",
    ]);
    expect(layer?.styles.slice(0, 2).map((style) => style.key)).toEqual([
      "jira_status:Backlog",
      "jira_status:In Review",
    ]);
  });
});
