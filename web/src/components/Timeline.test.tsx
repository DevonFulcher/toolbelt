import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, beforeAll, describe, expect, test } from "vitest";
import type { LaneState, TimelineLane } from "../api/generated";
import {
  ago,
  branch,
  branchExtras,
  cardExtras,
  catalog,
  DAY,
  detail,
  HOUR,
  laneState,
  MIN,
  noPr,
  NOW,
  pr,
  snapshot,
  withLaneStates,
} from "../testing/fixtures";
import { renderWith } from "../testing/render";
import { App } from "./App";

const phase = (start: number, end: number | null, kind: LaneState["kind"], text = "") => ({
  start: ago(start),
  end: end === null ? null : ago(end),
  kind,
  detail: text,
});
const mark = (agoMs: number, kind: TimelineLane["events"][number]["kind"], text = "") => ({
  t: ago(agoMs),
  kind,
  detail: text,
});

// What the server records for a PR opened 10 days ago, with a review and CI.
const lanes: TimelineLane[] = [
  {
    lane: "pr",
    events: [mark(10 * DAY, "pr_opened", "Add the thing")],
    phases: [phase(10 * DAY, null, "pr_open")],
  },
  {
    lane: "review",
    events: [mark(6 * DAY, "review_requested", "sam"), mark(2 * DAY, "review_approved", "sam")],
    phases: [phase(6 * DAY, 2 * DAY, "review_waiting"), phase(2 * DAY, null, "review_is_approved")],
  },
  {
    lane: "ci",
    events: [],
    phases: [phase(9 * DAY, 8 * DAY, "ci_failed"), phase(8 * DAY, null, "ci_success")],
  },
];

const approved = () =>
  withLaneStates(
    pr({ review: "approved", detail: detail({ created: ago(10 * DAY) }) }),
    laneState("review", "review_is_approved"),
  );

function show(status = approved(), extra: Parameters<typeof branchExtras>[1] = {}) {
  return renderWith(
    <App clock={() => NOW} />,
    snapshot([branch(1, "devon/a", { status })], undefined, {
      extras: cardExtras(branchExtras("1:devon/a", { lanes, ...extra })),
    }),
  );
}

const track = () => document.querySelector(".tl-track") as HTMLElement;
const rows = () => [...document.querySelectorAll<HTMLElement>(".tl-lane:not(.tl-axis-row)")];
const label = (row: HTMLElement) => row.querySelector(".tl-lane-label")?.textContent;

describe("a card's timeline", () => {
  test("is one uniform row per lane with history, PR, Review and CI like any other", () => {
    show();

    expect(rows().map(label)).toEqual(["PR", "Review", "CI"]);
    for (const row of rows()) {
      // The same label column and track in every row.
      expect([...row.children].map((c) => c.className)).toEqual(["tl-lane-label", "tl-lane-track"]);
    }
    expect(screen.getByText("started 10d ago")).toBeInTheDocument();
  });

  test("draws a lane's spans and markers from the catalog, as focusable, labelled items", () => {
    show();
    const review = rows()[1]!;

    const spans = review.querySelectorAll<HTMLElement>(".tl-lane-phase");
    expect([...spans].map((p) => p.className.match(/tl-lane-phase-(\w+)/)?.[1])).toEqual([
      "review_waiting",
      "review_is_approved",
    ]);
    expect(spans[0]).toHaveClass(`tone-${catalog.lane_phases.review_waiting.tone}`);
    const marks = [...review.querySelectorAll<HTMLElement>(".tl-mark")];
    expect(marks.map((m) => m.textContent)).toEqual([
      catalog.lane_events.review_requested.glyph,
      catalog.lane_events.review_approved.glyph,
    ]);
    for (const item of [...spans, ...marks]) expect(item).toHaveAttribute("tabindex", "0");
    // 10 days on the axis: the review request 6 days ago is 40% along.
    expect(Number.parseFloat(marks[0]!.style.left)).toBeCloseTo(40);
  });

  test("has no commit dots, commit markers, force pushes, Expand or Hide commits", () => {
    show();

    expect(document.querySelector(".tl-faint")).toBeNull();
    expect(document.querySelector(".tl-k-commit, .tl-k-commits, .tl-k-commit_failed, .tl-k-force_push")).toBeNull();
    expect(screen.queryByRole("button", { name: /commits/ })).toBeNull();
    expect(screen.queryByRole("button", { name: /Expand|Collapse/ })).toBeNull();
    expect(document.querySelector(".tl-list")).toBeNull();
    expect(document.querySelector(".tl-phase")).toBeNull();
  });

  test("has an axis with ticks and the now line, whose tooltip lists each lane's current state", () => {
    show(approved(), {
      lane_states: [laneState("agent", "agent_succeeded"), laneState("jira", "jira_status", "In Review")],
    });
    expect(track().querySelectorAll(".tl-tick").length).toBeGreaterThan(0);
    expect(screen.getByText("now")).toBeInTheDocument();
    const cap = track().querySelector<HTMLElement>(".tl-now") as HTMLElement;
    expect(cap).toHaveAttribute("tabindex", "0");

    fireEvent.mouseEnter(cap);

    const tip = screen.getByRole("tooltip");
    expect(tip).toHaveTextContent("Now");
    expect(tip).toHaveTextContent("Ago");
    const items = [...tip.querySelectorAll("li")].map((li) => li.textContent);
    // The status's lanes, then the card extras' (agent, Jira), in the catalog's order.
    expect(items).toEqual([
      "Next: Request review",
      "PR: Open",
      "Review: Approved",
      "CI: CI passed",
      "Merge: Clean",
      "Review threads: No unresolved threads",
      "Agent runs: Agent run done",
      "Jira status: In Review",
    ]);
  });

  test("the lane's label is the one its card slot carries", () => {
    show();
    const card = document.querySelector("article.card") as HTMLElement;

    for (const row of rows()) {
      const id = [...row.classList].find((c) => c.startsWith("tl-lane-") && c !== "tl-lane-label")?.slice(8) as string;
      expect(card.querySelector(`[data-slot="${id}"] .slot-label`)?.textContent, id).toBe(label(row));
    }
  });

  test("the lane's slot and the newest span of its row are the same colour", () => {
    show();
    const card = document.querySelector("article.card") as HTMLElement;

    for (const [id, last] of [
      ["review", "review_is_approved"],
      ["ci", "ci_success"],
      ["pr", "pr_open"],
    ] as const) {
      const row = rows().find((r) => r.classList.contains(`tl-lane-${id}`)) as HTMLElement;
      const spans = row.querySelectorAll(".tl-lane-phase");
      expect(spans[spans.length - 1], id).toHaveClass(`tone-${catalog.lane_phases[last].tone}`);
      expect(card.querySelector(`[data-slot="${id}"] .pill`), id).toHaveClass(`tone-${catalog.lane_phases[last].tone}`);
    }
  });

  test("starts at the earliest of the task's start, the PR's creation and the earliest lane item", () => {
    const withStart = (startedAgo: number, createdAgo: number, laneAgo: number) =>
      renderWith(
        <App clock={() => NOW} />,
        snapshot([
          branch(1, "devon/a", {
            started_at: ago(startedAgo),
            status: pr({ detail: detail({ created: ago(createdAgo) }) }),
          }),
        ], undefined, {
          extras: cardExtras(
            branchExtras("1:devon/a", {
              lanes: [{ lane: "slack", events: [mark(laneAgo, "slack_post", "Pat")], phases: [] }],
            }),
          ),
        }),
      );

    for (const [startedAgo, createdAgo, laneAgo, expected] of [
      [5, 4, 3, "started 5d ago"],
      [5, 8, 3, "started 8d ago"],
      [5, 4, 9, "started 9d ago"],
    ] as const) {
      const shown = withStart(startedAgo * DAY, createdAgo * DAY, laneAgo * DAY);
      expect(screen.getByText(expected)).toBeInTheDocument();
      shown.unmount();
    }
  });

  test("hovering or focusing a marker shows its tooltip, Escape hides it", () => {
    show();
    const approval = rows()[1]!.querySelector(".tl-k-review_approved") as HTMLElement;
    expect(approval).toHaveAttribute("aria-label", catalog.lane_events.review_approved.label);

    fireEvent.mouseEnter(approval);

    const tip = screen.getByRole("tooltip");
    expect(tip).toHaveTextContent("approved");
    expect(tip).toHaveTextContent("sam");
    expect(tip).toHaveTextContent("2d ago");
    expect(approval).toHaveAttribute("aria-describedby", "tl-tip");

    fireEvent.mouseLeave(approval);
    expect(screen.queryByRole("tooltip")).toBeNull();

    fireEvent.focus(approval);
    expect(screen.getByRole("tooltip")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("tooltip")).toBeNull();
  });

  test("a shaded span has a tooltip with its duration", () => {
    show();

    const span = rows()[1]!.querySelector(".tl-lane-phase-review_is_approved") as HTMLElement;
    fireEvent.focus(span);

    expect(screen.getByRole("tooltip")).toHaveTextContent("Approved");
    expect(screen.getByRole("tooltip")).toHaveTextContent("Duration");
  });

  test("a live update of the card redraws its rows", () => {
    const { store } = show();
    expect(rows().map(label)).toEqual(["PR", "Review", "CI"]);

    act(() => {
      store.getState().extrasChanged(
        cardExtras(
          branchExtras("1:devon/a", {
            lanes: [...lanes, { lane: "slack", events: [mark(HOUR, "slack_post", "Pat")], phases: [] }],
          }),
        ),
      );
    });

    expect(rows().map(label)).toEqual(["PR", "Review", "CI", "Slack"]);
  });

  test("the legend is built from the catalog's lanes and toggles with ?", () => {
    show();
    expect(document.querySelector(".tl-legend")).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "?" }));

    const legend = within(document.querySelector(".tl-legend") as HTMLElement);
    for (const spec of catalog.lanes.filter((lane) => lane.recorded)) {
      expect(legend.getAllByText(spec.label).length, spec.id).toBeGreaterThan(0);
      for (const kind of spec.events) {
        expect(legend.getAllByText(catalog.lane_events[kind].label).length, kind).toBeGreaterThan(0);
      }
      for (const kind of spec.phases) {
        expect(legend.getAllByText(catalog.lane_phases[kind].label).length, kind).toBeGreaterThan(0);
      }
    }
    for (const item of catalog.not_represented) {
      expect(legend.getAllByText(item.label).length).toBeGreaterThan(0);
    }
    // Resting states are drawn as nothing, so they are not in it.
    for (const text of ["No review", "Not queued", "No unresolved threads"]) {
      expect(legend.queryByText(text), text).toBeNull();
    }
    expect(screen.getByRole("button", { name: "?" })).toHaveAttribute("aria-pressed", "true");
  });

  test("a minute-old PR still lays out", () => {
    renderWith(
      <App clock={() => NOW} />,
      snapshot([
        branch(1, "devon/a", {
          status: pr({ detail: detail({ created: ago(MIN), pr_age: { text: "1m", since: ago(MIN) } }) }),
        }),
      ]),
    );

    expect(screen.getByText("started 1m ago")).toBeInTheDocument();
  });

  test("a PR whose history is unavailable says so instead of drawing", () => {
    renderWith(<App clock={() => NOW} />, snapshot([branch(1, "devon/a", { status: pr() })]));

    expect(screen.getByText("PR history unavailable")).toBeInTheDocument();
    expect(document.querySelector(".tl-lane")).toBeNull();
  });
});

describe("a merged PR", () => {
  test("ends at the merge", () => {
    renderWith(
      <App clock={() => NOW} />,
      snapshot([
        branch(1, "devon/a", {
          status: pr({
            pr: "merged",
            merge: "none",
            next: { label: "Done", who: "none", kind: "done", would_be: null },
            detail: detail({ created: ago(10 * DAY), ended: ago(2 * DAY) }),
          }),
        }),
      ], undefined, {
        extras: cardExtras(
          branchExtras("1:devon/a", {
            lanes: [
              {
                lane: "pr",
                events: [mark(10 * DAY, "pr_opened"), mark(2 * DAY, "pr_merged")],
                phases: [phase(10 * DAY, 2 * DAY, "pr_open")],
              },
            ],
          }),
        ),
      }),
      { search: "?done=1" },
    );

    expect(screen.getByText("merged 2d ago")).toBeInTheDocument();
    expect(track().querySelector(".tl-now")).toBeNull();
    const cap = track().querySelector(".tl-end-cap") as HTMLElement;
    fireEvent.mouseEnter(cap);
    expect(screen.getByRole("tooltip")).toHaveTextContent("Merged");
    expect(screen.getByRole("tooltip")).toHaveTextContent("PR: Merged");
    // The merge is the last thing on the axis: 100% along.
    const merged = rows()[0]!.querySelector(".tl-k-pr_merged") as HTMLElement;
    expect(Number.parseFloat(merged.style.left)).toBeCloseTo(100);
  });
});

describe("a task that started before its PR", () => {
  test("starts the axis at the task and draws the working phase of the PR lane", () => {
    renderWith(
      <App clock={() => NOW} />,
      snapshot([
        branch(1, "devon/a", {
          started_at: ago(10 * DAY),
          status: pr({ detail: detail({ created: ago(4 * DAY) }) }),
        }),
      ], undefined, {
        extras: cardExtras(
          branchExtras("1:devon/a", {
            lanes: [
              {
                lane: "pr",
                events: [mark(10 * DAY, "pr_started"), mark(4 * DAY, "pr_opened")],
                phases: [phase(10 * DAY, 4 * DAY, "pr_working"), phase(4 * DAY, null, "pr_open")],
              },
            ],
          }),
        ),
      }),
    );

    expect(screen.getByText("started 10d ago")).toBeInTheDocument();
    const working = rows()[0]!.querySelector<HTMLElement>(".tl-lane-phase-pr_working") as HTMLElement;
    expect(working.style.left).toBe("0%");
    expect(working.style.width).toBe("60%");
    fireEvent.focus(working);
    expect(screen.getByRole("tooltip")).toHaveTextContent("Working (no PR yet)");
  });

  test("a branch with no PR yet still gets an axis", () => {
    renderWith(
      <App clock={() => NOW} />,
      snapshot([branch(1, "devon/a", { started_at: ago(3 * DAY), status: noPr() })]),
    );

    expect(screen.getByText("started 3d ago")).toBeInTheDocument();
    expect(screen.queryByText(/no history to draw/)).toBeNull();
    expect(screen.getByText("now")).toBeInTheDocument();
  });
});

describe("the weekday lines and weekend bands", () => {
  // The viewer's timezone is the process's: fix it so the calendar is known.
  beforeAll(() => {
    process.env.TZ = "America/Chicago";
  });
  afterEach(() => {
    // jsdom lays nothing out: tests that need a width define one on the prototype.
    delete (HTMLElement.prototype as { clientWidth?: number }).clientWidth;
  });

  const trackWidth = (px: number) =>
    Object.defineProperty(HTMLElement.prototype, "clientWidth", { configurable: true, get: () => px });

  function showDays(days: number) {
    const long = detail({ created: ago(days * DAY) });
    return renderWith(
      <App clock={() => NOW} />,
      snapshot([branch(1, "devon/a", { status: pr({ detail: long }) })]),
    );
  }
  const lines = () => [...document.querySelectorAll<HTMLElement>(".tl-daygrid .tl-day")];
  const bands = () => document.querySelectorAll(".tl-daygrid .tl-weekend");

  test("every midnight gets a line (labelled with its weekday) and each weekend a band", () => {
    trackWidth(600);
    showDays(10);

    // Sat 10 Oct 07:00 to Tue 20 Oct 07:00 (Chicago): midnights of the 11th to the 20th.
    expect(lines().map((l) => l.dataset.weekday)).toEqual([
      "Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Mon", "Tue",
    ]);
    expect(bands()).toHaveLength(2);
    expect([...document.querySelectorAll(".tl-day-label")].map((l) => l.textContent)).toEqual([
      "Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun", "Mon", "Tue",
    ]);
  });

  test("the grid never takes the pointer and is hidden from assistive tech", () => {
    showDays(10);
    const grid = document.querySelector(".tl-daygrid") as HTMLElement;

    expect(grid).toHaveAttribute("aria-hidden", "true");
    expect(grid.closest(".tl-track")).not.toBeNull();
    // The markers and phases are siblings drawn after it, so they stay on top.
    expect(grid.nextElementSibling).toHaveClass("tl-axis");
  });

  test("crowded: only Mondays keep a line, weekends keep their bands", () => {
    trackWidth(200);
    showDays(21);

    expect(lines().map((l) => l.dataset.weekday)).toEqual(["Mon", "Mon", "Mon"]);
    expect(bands().length).toBeGreaterThanOrEqual(3);
  });

  test("very crowded: only the weekend bands", () => {
    trackWidth(200);
    showDays(60);

    expect(lines()).toHaveLength(0);
    expect(bands().length).toBeGreaterThanOrEqual(8);
  });

  test("initials where three letters would collide", () => {
    trackWidth(150);
    showDays(8);

    // 150px over 8 days is 19px a day.
    expect(lines().length).toBeGreaterThan(0);
    for (const label of document.querySelectorAll(".tl-day-label")) {
      expect(label.textContent).toHaveLength(1);
    }
  });

  test("the legend explains them as plain decoration", () => {
    showDays(10);
    fireEvent.click(screen.getByRole("button", { name: "?" }));

    const legend = within(document.querySelector(".tl-legend") as HTMLElement);
    expect(legend.getByText("Days (decoration)")).toBeInTheDocument();
    expect(legend.getByText("Weekday line")).toBeInTheDocument();
    expect(legend.getByText("Weekend")).toBeInTheDocument();
  });
});

describe("a card's lanes", () => {
  test("draw under the axis, one row per source with history, and are in the legend", () => {
    renderWith(
      <App clock={() => NOW} />,
      snapshot([branch(1, "devon/a", { status: approved() })], undefined, {
        extras: cardExtras(
          branchExtras("1:devon/a", {
            lanes: [
              ...lanes,
              {
                lane: "agent",
                events: [],
                phases: [phase(3 * DAY, 3 * DAY - HOUR, "agent_succeeded", "fix ci")],
              },
            ],
          }),
        ),
      }),
    );

    expect(rows().map(label)).toEqual(["PR", "Review", "CI", "Agent runs"]);
    expect(rows()[3]!.querySelectorAll(".tl-lane-phase")).toHaveLength(1);
    fireEvent.click(screen.getByTitle("What do the glyphs, colours and spans mean?"));
    expect(within(document.querySelector(".tl-legend") as HTMLElement).getByText("Agent runs")).toBeInTheDocument();
  });

  test("a lane whose older history was cut off says so in its label", () => {
    renderWith(
      <App clock={() => NOW} />,
      snapshot([branch(1, "devon/a", { started_at: ago(3 * DAY), status: pr({ detail: detail({ created: ago(3 * DAY) }) }) })], undefined, {
        extras: cardExtras(
          branchExtras("1:devon/a", {
            lanes: [
              {
                lane: "jira",
                events: [mark(2 * DAY, "jira_history_truncated", "capped")],
                phases: [phase(2 * DAY, null, "jira_status", "In Review")],
              },
            ],
          }),
        ),
      }),
    );

    expect(rows().map(label)).toEqual(["Jira status"]);
  });
});
