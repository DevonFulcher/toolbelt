import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import type {
  Branch,
  BranchClaim,
  BranchExtras,
  BehindBaseInfo,
  CardValidation,
  LoadedStatus,
  MergeQueueInfo,
  RemoveInfo,
  SetParentInfo,
  SiblingConflict,
  SiblingConflictsInfo,
  SlackInfo,
} from "../api/generated";
import {
  branch,
  branchExtras,
  cardExtras,
  catalog,
  detail,
  laneState,
  noPr,
  pr,
  repo,
  snapshot,
  withLaneStates,
  DAY,
  NOW,
} from "../testing/fixtures";
import { renderWith } from "../testing/render";
import { App } from "./App";

// A spy on the pills each card renders: a card that re-renders re-renders
// its pills, so counting by their text shows which cards re-rendered.
const pillRenders = vi.hoisted(() => new Map<string, number>());
vi.mock("./presentation", async (original) => {
  const actual = await original<typeof import("./presentation")>();
  return {
    ...actual,
    Pill: (props: Parameters<typeof actual.Pill>[0]) => {
      pillRenders.set(
        props.children,
        (pillRenders.get(props.children) ?? 0) + 1,
      );
      return actual.Pill(props);
    },
  };
});

// The labels of a card whose status has the lanes of its own (Next, Blockers, PR, Review,
// CI, Merge, Review threads) and no card extras yet. A lane slot's label is the
// lane's label in the catalog, so it equals its timeline row's.
const SLOT_LABELS: Record<string, string> = {
  repo: "Repo",
  branch: "Branch",
  next: "Next",
  blockers: "Blockers",
  pr: "PR",
  review: "Review",
  ci: "CI",
  git: "Merge",
  comments: "Review threads",
  conflict_commit: "Conflict commit",
  lines: "Lines",
  task: "Task",
  task_title: "Task title",
  slack_age: "Post age",
  assigned_review: "Assigned Review",
  review_progress: "Review progress",
  agent_status: "Autonomous agent",
  agent: "Agent runs",
  agent_runs: "Number of Autonomous Runs",
  agent_latest_runs: "Latest runs",
  cost: "Cost",
  agent_cost: "Autonomous agent cost",
  ancestors: "Ancestors",
  descendants: "Descendants",
  task_age: "Task age",
  estimate: "Estimated finish",
  pr_age: "PR age",
  in_draft: "In draft",
  review_requested: "Review requested",
  ci_failures: "CI failures",
  title: "PR title",
  timeline: "Timeline",
};

function showCards(
  branches: Branch[],
  options: Parameters<typeof renderWith>[2] = {},
  repos = [repo(1, "api")],
) {
  return renderWith(
    <App clock={() => NOW} />,
    snapshot(branches, repos),
    options,
  );
}

/** `{slot: [label, state, text]}` for one card. */
function slotsOf(name: string): Record<string, [string, string, string]> {
  const card = [...document.querySelectorAll<HTMLElement>("article.card")].find(
    (el) => within(el).queryByText(name, { selector: ".branch" }),
  );
  expect(card, `card of ${name}`).toBeTruthy();
  const out: Record<string, [string, string, string]> = {};
  for (const slot of (card as HTMLElement).querySelectorAll<HTMLElement>(
    ".slot",
  )) {
    const state =
      [...slot.classList].find((c) => c.startsWith("v-"))?.slice(2) ?? "";
    const label = slot.querySelector(".slot-label")?.textContent ?? "";
    const value = (slot.querySelector(".slot-value")?.textContent ?? "")
      .replace(/\s+/g, " ")
      .trim();
    out[slot.dataset.slot as string] = [label, state, value];
  }
  return out;
}

const labels = (slots: Record<string, [string, string, string]>) =>
  Object.fromEntries(
    Object.entries(slots).map(([key, [label]]) => [key, label]),
  );

describe("a card's labelled slots", () => {
  test("a populated card labels every value", () => {
    const full: LoadedStatus = pr({
      pr_number: 8,
      pr_url: "https://github.com/o/r/pull/8",
      review: "requested",
      open_comments: 3,
      open_comments_bot: 1,
      merge: "conflicts",
      conflict: {
        sha: "abcdef1234567",
        subject: "Rewrite the loader",
        url: "https://github.com/o/r/commit/abcdef1234567",
        files: ["src/a.py", "src/b.py", "src/c.py", "src/d.py"],
        source: "pr",
        step: null,
        steps: null,
      },
      next: {
        label: "Resolve conflicts",
        who: "you",
        kind: "resolve_conflicts",
      },
      detail: detail({
        title: "Add <b>the</b> thing",
        pr_age: { text: "5d", since: new Date(NOW - 5 * DAY).toISOString() },
        review_request_age: {
          text: "1d",
          since: new Date(NOW - DAY).toISOString(),
        },
        ci_failures: 2,
        additions: 120,
        deletions: 4,
        review_submissions: [
          {
            author: "sam",
            body: "Looks good to me.",
            submitted_at: "2026-10-05T09:00:00Z",
          },
        ],
      }),
    });
    const draft = pr({
      pr: "draft",
      pr_number: 7,
      ci: "failed",
      next: { label: "Fix / re-run CI", who: "you", kind: "fix_ci" },
      detail: detail({
        is_draft: true,
        draft_age: { text: "5d", since: new Date(NOW - 5 * DAY).toISOString() },
      }),
    });
    showCards([
      branch(1, "devon/a", {
        status: draft,
        children: [{ id: "1:devon/b", name: "devon/b" }],
        stack_pos: 1,
        stack_height: 2,
        task: { label: "ABC-1", href: "https://tasks.example/abc-1" },
      }),
      branch(1, "devon/b", { parent: "devon/a", status: full }),
    ]);

    const b = slotsOf("devon/b");
    const a = slotsOf("devon/a");

    expect(labels(b)).toEqual(SLOT_LABELS);
    expect(b.next[2]).toBe("Resolve conflicts needs you");
    expect(b.pr).toEqual(["PR", "ok", "Open #8"]);
    expect(b.ci[2]).toBe("CI passed");
    expect(b.review[2]).toContain("Waiting for review");
    expect(b.comments.slice(0, 2)).toEqual(["Review threads", "ok"]);
    expect(b.comments[2]).toContain("Unresolved threads");
    expect(b.comments[2]).toContain("2 from people");
    expect(b.comments[2]).toContain("1 from bots");
    expect(screen.getByText("2 from people")).toBeVisible();
    expect(screen.getByText("1 from bots")).toBeVisible();
    expect(b.review[2]).toContain("Read review text (1)");
    expect(b.comments[2]).not.toContain("Read review text");
    fireEvent.click(screen.getByText("Read review text (1)"));
    expect(screen.getByText("Looks good to me.")).toBeVisible();
    expect(b.git).toEqual(["Merge", "ok", "Conflicting"]);
    expect(b.conflict_commit[1]).toBe("ok");
    expect(b.conflict_commit[2]).toContain("abcdef1 Rewrite the loader");
    expect(b.conflict_commit[2]).toContain(
      "first commit that conflicts with the base: src/a.py, src/b.py, src/c.py and 1 more",
    );
    expect(
      document.querySelector(
        'article[data-id="1:devon/b"] [data-slot="conflict_commit"] a',
      ),
    ).toHaveAttribute("href", "https://github.com/o/r/commit/abcdef1234567");
    expect(a.conflict_commit).toEqual(["Conflict commit", "na", "no conflict"]);
    expect(b.pr_age[2]).toBe("5d");
    expect(b.lines[2]).toBe("+120 -4");
    expect(
      document.querySelector(
        'article[data-id="1:devon/b"] [data-slot="lines"] .lines-added',
      ),
    ).toHaveTextContent("+120");
    expect(
      document.querySelector(
        'article[data-id="1:devon/b"] [data-slot="lines"] .lines-deleted',
      ),
    ).toHaveTextContent("-4");
    expect(b.in_draft).toEqual(["In draft", "na", "not a draft"]);
    expect(b.review_requested).toEqual(["Review requested", "ok", "1d"]);
    expect(b.ci_failures[2]).toBe("2 failures");
    expect(
      document.querySelector(
        'article[data-id="1:devon/b"] [data-slot="ci_failures"] .pill',
      ),
    ).toHaveClass("tone-red");
    expect(b.ancestors[2]).toBe("1");
    expect(b.descendants[2]).toBe("0");
    // The title is text, never markup.
    expect(b.title[2]).toBe("Add <b>the</b> thing");
    expect(b.task[1]).toBe("gap");
    expect(b.task[2]).toBe("no task linked");

    expect(a.task).toEqual(["Task", "ok", "ABC-1"]);
    expect(a.in_draft[2]).toBe("5d");
    expect(a.ancestors[2]).toBe("0");
    expect(a.descendants[2]).toBe("1");
  });

  test("a branch has a Review in toolbelt link to the Review tab, against its parent or origin/main when it has none", () => {
    showCards([branch(1, "devon/a"), branch(1, "devon/b", { parent: "main" })]);
    const card = (name: string) =>
      document.querySelector(`article[data-id="1:${name}"]`) as HTMLElement;
    const params = (name: string) =>
      new URL(
        within(card(name))
          .getByRole("link", { name: "Review in toolbelt" })
          .getAttribute("href") ?? "",
        "http://x",
      ).searchParams;

    expect(params("devon/a").get("view")).toBe("review");
    expect(params("devon/a").get("base")).toBe("origin/main");
    expect(params("devon/a").get("head")).toBe("devon/a");
    expect(params("devon/b").get("base")).toBe("main");
  });

  test("Human comments and Address review link to the one review comment, or to the PR when there are several", () => {
    const address = {
      label: "Address review",
      who: "you",
      kind: "address_review",
    } as const;
    showCards([
      branch(1, "devon/one", {
        status: pr({
          review: "reviewed",
          open_comments: 1,
          open_comment_url: "https://github.com/o/r/pull/5#discussion_r1",
          next: address,
        }),
      }),
      branch(1, "devon/many", {
        status: pr({ review: "reviewed", open_comments: 3, next: address }),
      }),
      branch(1, "devon/none", {
        status: pr({ pr_url: null, open_comments: 2, next: address }),
      }),
    ]);
    const card = (name: string) =>
      document.querySelector(`article[data-id="1:${name}"]`) as HTMLElement;

    const one = within(card("devon/one"));
    expect(one.getByRole("link", { name: "1 from people" })).toHaveAttribute(
      "href",
      "https://github.com/o/r/pull/5#discussion_r1",
    );
    expect(one.getByRole("link", { name: "Address review" })).toHaveAttribute(
      "href",
      "https://github.com/o/r/pull/5#discussion_r1",
    );
    const many = within(card("devon/many"));
    expect(many.getByRole("link", { name: "3 from people" })).toHaveAttribute(
      "href",
      "https://github.com/o/r/pull/5",
    );
    expect(many.getByRole("link", { name: "Address review" })).toHaveAttribute(
      "href",
      "https://github.com/o/r/pull/5",
    );
    // No PR link known: the pills stay plain text.
    expect(
      within(card("devon/none")).queryByRole("link", {
        name: "Address review",
      }),
    ).toBeNull();
  });

  test("the task age counts from when the task started, and says so when unknown", () => {
    showCards([
      branch(1, "devon/a", {
        started_at: new Date(NOW - 8 * DAY).toISOString(),
        status: noPr(),
      }),
      branch(1, "devon/b", { status: noPr() }),
    ]);

    expect(slotsOf("devon/a").task_age).toEqual(["Task age", "ok", "8d"]);
    expect(slotsOf("devon/b").task_age).toEqual([
      "Task age",
      "gap",
      "no start recorded",
    ]);
  });

  test("the task age is not shown once the PR is merged", () => {
    showCards(
      [
        branch(1, "devon/m", {
          started_at: new Date(NOW - 8 * DAY).toISOString(),
          status: pr({
            pr: "merged",
            merge: "none",
            review: "approved",
            next: { label: "Done", who: "none", kind: "done" },
          }),
        }),
      ],
      { search: "?done=1" },
    );

    expect(slotsOf("devon/m").task_age).toEqual([
      "Task age",
      "na",
      "n/a (PR merged)",
    ]);
  });

  test("a card without a PR still has every slot, each saying why it is empty", () => {
    showCards([branch(1, "devon/a", { status: noPr() })]);

    const found = slotsOf("devon/a");

    expect(labels(found)).toEqual(SLOT_LABELS);
    expect(found.next[2]).toBe("Open PR needs you");
    // The lanes say what they rest in; the plain slots say there is no PR.
    expect(found.pr).toEqual(["PR", "ok", "Working (no PR yet)"]);
    expect(found.review).toEqual(["Review", "na", "No review"]);
    expect(found.ci).toEqual(["CI", "na", "No CI"]);
    expect(found.git).toEqual(["Merge", "na", "No PR"]);
    expect(found.comments).toEqual([
      "Review threads",
      "na",
      "No unresolved threads",
    ]);
    for (const key of [
      "conflict_commit",
      "lines",
      "pr_age",
      "in_draft",
      "review_requested",
      "ci_failures",
      "title",
    ]) {
      expect(found[key].slice(1), key).toEqual(["na", "no PR"]);
    }
    // No start recorded and no PR: nothing to draw, and no chip row repeating
    // the slots above.
    expect(found.timeline[1]).toBe("ok");
    expect(found.timeline[2]).toContain("no PR yet: no history to draw");
    expect(found.task_age).toEqual(["Task age", "gap", "no start recorded"]);
    expect(found.timeline[2]).not.toContain("Open PR");
    // Missing but settable reads as a gap, not as "not applicable".
    expect(found.task).toEqual(["Task", "gap", "no task linked"]);
    expect(found.ancestors[2]).toBe("0");
    expect(found.descendants[2]).toBe("0");
  });

  test("zero and empty values are explicit", () => {
    showCards(
      [
        branch(1, "devon/q", {
          status: pr({ ci: "none", pr_number: 9, detail: detail() }),
        }),
        branch(1, "devon/m", {
          status: pr({
            pr: "merged",
            merge: "none",
            review: "approved",
            next: { label: "Done", who: "none", kind: "done" },
          }),
        }),
      ],
      { search: "?done=1" },
    );

    const found = slotsOf("devon/q");

    expect(labels(found)).toEqual(SLOT_LABELS);
    // A lane at rest is muted, whatever its tone.
    expect(found.ci).toEqual(["CI", "na", "No CI"]);
    expect(found.review).toEqual(["Review", "na", "No review"]);
    expect(found.comments).toEqual([
      "Review threads",
      "na",
      "No unresolved threads",
    ]);
    expect(found.git).toEqual(["Merge", "na", "Clean"]);
    expect(found.in_draft).toEqual(["In draft", "na", "not a draft"]);
    expect(found.review_requested).toEqual([
      "Review requested",
      "na",
      "not requested",
    ]);
    expect(found.ci_failures).toEqual(["CI failures", "ok", "0 failures"]);
    const card = document.querySelector(
      'article[data-id="1:devon/q"]',
    ) as HTMLElement;
    expect(card.querySelector('[data-slot="ci_failures"] .pill')).toHaveClass(
      "tone-green",
    );
    expect(card.querySelector('[data-slot="comments"] .pill')).toHaveClass(
      "tone-green",
    );
    expect(card.querySelector('[data-slot="git"] .pill')).toHaveClass(
      "tone-green",
    );
    // A merged PR's merge lane says why it is empty.
    expect(slotsOf("devon/m").git).toEqual(["Merge", "na", "No PR"]);
  });

  test("a PR without its history says the details are unavailable", () => {
    showCards([branch(1, "devon/a", { status: pr({ detail: null }) })]);

    const found = slotsOf("devon/a");

    expect(found.pr_age.slice(1)).toEqual(["na", "PR details unavailable"]);
    expect(found.title.slice(1)).toEqual(["na", "PR details unavailable"]);
    expect(found.timeline[2]).toContain("PR history unavailable");
  });

  test("slots are grouped into Git, PR, Task, Agent and Spend boxes, with the timeline below them", () => {
    showCards([
      branch(1, "devon/a", { status: pr({ detail: detail() }) }),
      branch(1, "devon/b"),
    ]);

    for (const card of document.querySelectorAll<HTMLElement>("article.card")) {
      const groups = [...card.querySelectorAll<HTMLElement>(":scope > .group")];
      expect(groups.map((g) => g.getAttribute("aria-label"))).toEqual([
        "Git",
        "PR",
        "Task",
        "Agent",
      ]);
      expect(
        groups.map((g) => g.querySelector(".group-title > span")?.textContent),
      ).toEqual(["Git", "PR", "Task", "Agent"]);
      const keys = groups.map((g) =>
        [...g.querySelectorAll<HTMLElement>(".slot")].map(
          (s) => s.dataset.slot,
        ),
      );
      expect(keys).toEqual([
        ["repo", "branch", "ancestors", "descendants"],
        [
          "title",
          "pr",
          "review",
          "ci",
          "git",
          "comments",
          "conflict_commit",
          "lines",
          "pr_age",
          "in_draft",
          "review_requested",
          "ci_failures",
        ],
        [
          "next",
          "blockers",
          "task_age",
          "estimate",
          "task",
          "task_title",
          "slack_age",
          "assigned_review",
          "review_progress",
        ],
        [
          "agent_status",
          "agent_runs",
          "agent",
          "agent_latest_runs",
          "cost",
          "agent_cost",
        ],
      ]);
      // The timeline is its own box, the last child, not one of the groups.
      const timeline = card.lastElementChild as HTMLElement;
      expect(timeline).toHaveClass("g-timeline");
      expect(timeline).not.toHaveClass("group");
      expect(timeline.querySelector('[data-slot="timeline"]')).not.toBeNull();
    }
  });

  test("an unloaded card has every slot saying loading", () => {
    showCards([branch(1, "devon/a")]);

    const found = slotsOf("devon/a");

    expect(labels(found)).toEqual(SLOT_LABELS);
    for (const key of Object.keys(SLOT_LABELS)) {
      if (
        [
          "repo",
          "branch",
          "ancestors",
          "descendants",
          "task",
          "task_title",
          "slack_age",
          "assigned_review",
          "review_progress",
          "session",
          "task_age",
          "estimate",
          "agent_status",
          "agent_runs",
          "agent",
          "agent_latest_runs",
          "cost",
          "agent_cost",
        ].includes(key)
      )
        continue;
      expect(found[key].slice(1), key).toEqual(["na", "loading…"]);
    }
  });

  test("a failed lookup and a missing checkout each say so", () => {
    showCards(
      [
        branch(1, "devon/a", { status: { load: "failed" } }),
        branch(2, "devon/b", { status: { load: "loading" } }),
      ],
      {},
      [repo(1, "api"), repo(2, "gone", { path_missing: true })],
    );

    expect(slotsOf("devon/a").pr[2]).toBe("status unavailable");
    expect(
      screen.getAllByTitle("gh could not look up this branch's PR").length,
    ).toBeGreaterThan(0);
    expect(slotsOf("devon/b").pr[2]).toBe("repo path missing");
    expect(
      screen.getByText(/gone: checkout no longer exists at \/work\/gone/),
    ).toBeInTheDocument();
  });

  test("every lane slot a card renders is a lane of the catalog, labelled as the lane is", () => {
    showCards([
      branch(1, "devon/a", { status: pr({ detail: detail() }) }),
      branch(1, "devon/b", { status: noPr() }),
      branch(1, "devon/c"),
    ]);
    const lanes = new Map(
      catalog.lanes.map((lane) => [lane.id as string, lane.label]),
    );

    for (const name of ["devon/a", "devon/b", "devon/c"]) {
      const found = slotsOf(name);
      for (const lane of ["pr", "review", "ci", "git", "comments", "agent"]) {
        expect(found[lane][0], `${name} ${lane}`).toBe(lanes.get(lane));
      }
    }
  });

  test("the task and its title are separate fields, or the title says why it is unavailable", () => {
    const withTask = (live: Branch["task_live"]) =>
      branch(1, "devon/a", {
        status: noPr(),
        task: { label: "ABC-1", href: "https://tasks.example/abc-1" },
        task_fetchable: true,
        task_live: live,
      });
    const { store } = showCards([withTask({ state: "loading" })]);
    expect(slotsOf("devon/a").task).toEqual(["Task", "ok", "ABC-1"]);
    expect(slotsOf("devon/a").task_title).toEqual([
      "Task title",
      "na",
      "loading…",
    ]);

    act(() => {
      store
        .getState()
        .taskChanged(
          "1:devon/a",
          { state: "info", title: "Fix it", status: "In Progress" },
          1,
        );
    });
    expect(slotsOf("devon/a").task).toEqual(["Task", "ok", "ABC-1"]);
    expect(slotsOf("devon/a").task_title).toEqual([
      "Task title",
      "ok",
      "Fix it",
    ]);

    act(() => {
      store
        .getState()
        .taskChanged(
          "1:devon/a",
          { state: "unavailable", reason: "JIRA_API_TOKEN not set" },
          2,
        );
    });
    expect(slotsOf("devon/a").task_title[2]).toBe("details unavailable ⚠");
    expect(screen.getByTitle("JIRA_API_TOKEN not set")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "ABC-1" })).toHaveAttribute(
      "href",
      "https://tasks.example/abc-1",
    );
  });

  test("the task's status is the Jira lane's slot, from the card extras, in the lane's colour", () => {
    const { store } = showCards([
      branch(1, "devon/a", {
        status: noPr(),
        task: { label: "ABC-1", href: null },
      }),
    ]);
    expect(slotsOf("devon/a").jira).toBeUndefined();

    act(() => {
      store
        .getState()
        .extrasChanged(
          cardExtras(
            branchExtras("1:devon/a", {
              lane_states: [laneState("jira", "jira_status", "In Progress")],
            }),
          ),
        );
    });

    expect(slotsOf("devon/a").jira).toEqual([
      "Jira status",
      "ok",
      "In Progress",
    ]);
    expect(document.querySelector('[data-slot="jira"] .pill')).toHaveClass(
      "tone-accent",
    );
  });

  test("the review progress is the Review tab's indicator for the branch, a link to that tab", () => {
    const { store } = showCards([
      branch(1, "devon/a", { status: noPr(), parent: "devon/base" }),
    ]);
    expect(slotsOf("devon/a").review_progress).toEqual([
      "Review progress",
      "na",
      "–",
    ]);

    act(() => {
      store.getState().extrasChanged(
        cardExtras(
          branchExtras("1:devon/a", {
            review_progress: {
              base: "devon/base",
              files: 4,
              viewed_files: 1,
              added: 12,
              deleted: 3,
              total_lines: 60,
              remaining_lines: 15,
            },
          }),
        ),
      );
    });

    expect(slotsOf("devon/a").review_progress).toEqual([
      "Review progress",
      "ok",
      "+12 -3 left75%",
    ]);
    const link = screen.getByTitle(
      /1 \/ 4 files acknowledged against devon\/base/,
    );
    expect(link).toHaveAttribute(
      "href",
      expect.stringContaining("view=review"),
    );
    expect(link.querySelector("progress")).toHaveAttribute("value", "45");
  });

  test("a branch with no task has nothing in the title", () => {
    showCards([branch(1, "devon/a", { status: noPr() })]);

    expect(slotsOf("devon/a").task_title).toEqual(["Task title", "na", "–"]);
    expect(slotsOf("devon/a").jira).toBeUndefined();
  });
});

describe("a lane's slot", () => {
  const slotOf = (id: string) =>
    document.querySelector(`article.card [data-slot="${id}"]`) as HTMLElement;
  const pill = (id: string) => slotOf(id).querySelector(".pill") as HTMLElement;

  test("is the lane's label and its latest state as a pill in the colour the catalog gives that state", () => {
    const status = withLaneStates(
      pr({
        pr_number: 8,
        ci: "failed",
        review: "reviewed",
        merge: "conflicts",
        open_comments: 2,
        open_comments_bot: 1,
      }),
      laneState("agent", "agent_failed", undefined, "fix ci: it broke"),
    );
    showCards([branch(1, "devon/a", { status })]);

    for (const [lane, kind, text] of [
      ["pr", "pr_open", "Open"],
      ["review", "review_is_changes_requested", "Changes requested"],
      ["ci", "ci_failed", "CI failed"],
      ["git", "git_conflicting", "Conflicting"],
      ["comments", "comments_open", "Unresolved threads"],
    ] as const) {
      const spec = catalog.lanes.find((l) => l.id === lane)!;
      expect(slotOf(lane).querySelector(".slot-label")).toHaveTextContent(
        spec.label,
      );
      expect(pill(lane), lane).toHaveTextContent(text);
      expect(pill(lane), lane).toHaveClass(
        `tone-${catalog.lane_phases[kind].tone}`,
      );
    }
    // The state's detail is the pill's tooltip.
    expect(pill("comments")).toHaveAttribute(
      "title",
      "1 from people, 1 from bots",
    );
  });

  test("is muted while the lane rests, whatever the colour of that state", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({ pr_number: 8, review: "none", merge: "clean" }),
      }),
    ]);

    for (const lane of ["review", "git", "comments"]) {
      const spec = catalog.lanes.find((l) => l.id === lane)!;
      const kind =
        lane === "review"
          ? "review_none"
          : lane === "git"
            ? "git_clean"
            : "comments_none";
      expect(spec.resting).toContain(kind);
      expect(slotOf(lane)).toHaveClass("v-na");
    }
    expect(slotOf("pr")).toHaveClass("v-ok");
    expect(slotOf("ci")).toHaveClass("v-ok");
  });

  test("a lane that has no state has no slot", () => {
    showCards([branch(1, "devon/a", { status: pr({ pr_number: 8 }) })]);

    for (const lane of [
      "slack",
      "merge_queue",
      "decision",
      "personal_review",
      "siblings",
      "jira",
    ]) {
      expect(slotOf(lane), lane).toBeNull();
    }
  });

  test("the slot of a lane that has controls holds them, and Next keeps only its pill and action buttons", () => {
    const status = withLaneStates(
      pr({
        pr_number: 8,
        ci: "running",
        review: "approved",
        next: {
          label: "Waiting on CI",
          who: "ci",
          kind: "wait_ci",
          would_be: null,
        },
      }),
      laneState("claim", "claim_agent_worktree"),
      laneState("slack", "slack_posted"),
      laneState("merge_queue", "merge_queued"),
      laneState("siblings", "siblings_conflict"),
      laneState("decision", "decision_pending"),
    );
    const holder = {
      holder: "s1",
      kind: "agent" as const,
      state: "working" as const,
      link: null,
      age: { text: "5m", since: null },
      stale: false,
    };
    showCards([
      branch(1, "devon/a", {
        status,
        claim: { holders: [holder] },
        slack: {
          posted: true,
          last_kind: "post",
          last_at: null,
          bump_due: false,
          posting: false,
          publishing: false,
          skipped: false,
          notice: null,
          thread_link: "https://s.slack.com/archives/C1/p1",
          assignee: null,
        },
        merge_queue: {
          can_queue: false,
          queued: true,
          merging: false,
          queued_at: null,
          paused_until: null,
          notice: null,
        },
        sibling_conflicts: {
          head_known: true,
          prominent: true,
          conflicts: [
            {
              branch_id: "1:devon/b",
              name: "devon/b",
              state: "conflict",
              files: ["a"],
              more: 0,
            },
          ],
        },
      }),
    ]);

    const next = slotOf("next");
    expect(next).toHaveTextContent("Waiting on CI");
    expect(next).toHaveTextContent("waiting on CI");
    expect(
      next.querySelector(
        ".claim-chip, .sibling-conflicts, .queue-pill, button",
      ),
    ).toBeNull();
    expect(next.querySelector(".pill")).toHaveClass(
      `tone-${catalog.lane_phases.next_wait_ci.tone}`,
    );
    expect(
      within(slotOf("claim")).getByText("agent working"),
    ).toBeInTheDocument();
    expect(
      within(slotOf("slack")).getByRole("link", { name: "Shared in Slack" }),
    ).toBeInTheDocument();
    expect(
      within(slotOf("merge_queue")).getByRole("button", { name: "Cancel" }),
    ).toBeInTheDocument();
    expect(
      within(slotOf("siblings")).getByRole("button", {
        name: /Show conflict details/,
      }),
    ).toBeInTheDocument();
    expect(
      within(slotOf("decision")).getByRole("button", { name: "Answer" }),
    ).toBeInTheDocument();
  });

  test("a lane's pill is the link to where the state is shown, with no second link beside it", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({
          pr: "draft",
          pr_number: 306,
          pr_url: "https://github.com/o/r/pull/306",
          open_comments: 1,
        }),
      }),
    ]);

    const href = (lane: string) =>
      slotOf(lane).querySelector("a.pill-link")?.getAttribute("href");
    expect(
      within(slotOf("pr")).getByRole("link", { name: "In draft #306" }),
    ).toHaveAttribute("href", "https://github.com/o/r/pull/306");
    expect(slotOf("pr").querySelectorAll("a")).toHaveLength(1);
    expect(href("review")).toBe("https://github.com/o/r/pull/306");
    expect(href("ci")).toBe("https://github.com/o/r/pull/306/checks");
    expect(href("git")).toBe("https://github.com/o/r/pull/306");
    expect(href("comments")).toBe("https://github.com/o/r/pull/306");
  });

  test("a lane's pill is plain text without a PR to go to", () => {
    showCards([branch(1, "devon/none", { status: noPr() })]);

    expect(slotOf("pr").querySelector("a")).toBeNull();
    expect(slotOf("ci").querySelector("a")).toBeNull();
  });

  test("an action pill is a button with the pill look", () => {
    showCards([branch(1, "devon/a", { status: pr() })]);

    expect(screen.getByRole("button", { name: "Refresh" })).toHaveClass(
      "pill",
      "pill-button",
    );
  });

  test("the PR lane holds the PR link and its copy button, the Review lane the review text", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({
          pr_number: 8,
          pr_url: "https://github.com/o/r/pull/8",
          review: "approved",
          detail: detail({
            review_submissions: [
              {
                author: "sam",
                body: "Fine.",
                submitted_at: "2026-10-05T09:00:00Z",
              },
            ],
          }),
        }),
      }),
    ]);

    expect(
      within(slotOf("pr")).getByRole("link", { name: "Open #8" }),
    ).toHaveAttribute("href", "https://github.com/o/r/pull/8");
    expect(
      within(slotOf("pr")).getByRole("button", { name: /Copy/ }),
    ).toBeInTheDocument();
    expect(
      within(slotOf("review")).getByText("Read review text (1)"),
    ).toBeInTheDocument();
    expect(slotOf("next")).not.toHaveTextContent("Read review text");
  });

  test("Next's merge button stays in Next, and the Merging… state is the merge queue lane's", () => {
    const ready = pr({
      pr_number: 8,
      review: "approved",
      next: { label: "Merge", who: "you", kind: "merge" },
    });
    showCards([branch(1, "devon/a", { status: ready })]);

    expect(
      within(slotOf("next")).getByRole("button", { name: "Merge" }),
    ).toBeInTheDocument();
  });
});

describe("live patches", () => {
  test("a status patch re-renders only that branch's card", () => {
    const a = branch(1, "devon/a", {
      status: pr({ ci: "success", pr_number: 1 }),
    });
    const b = branch(1, "devon/b", {
      status: pr({ ci: "running", pr_number: 2 }),
    });
    const { store } = showCards([a, b]);
    expect(slotsOf("devon/a").ci[2]).toBe("CI passed");
    pillRenders.clear();

    act(() => {
      store
        .getState()
        .statusChanged("1:devon/a", pr({ ci: "failed", pr_number: 1 }), 1);
    });

    expect(slotsOf("devon/a").ci[2]).toBe("CI failed");
    expect(pillRenders.get("CI failed")).toBeGreaterThan(0);
    // devon/b's card (its CI pill says "Waiting on CI") was not rendered again.
    expect(pillRenders.get("Waiting on CI")).toBeUndefined();
  });
});

describe("waiting for replies", () => {
  test("a PR whose threads you all replied to reads Waiting for replies, waiting on others", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({
          open_comments: 2,
          next: {
            label: "Waiting for replies",
            who: "others",
            kind: "await_reply",
            would_be: null,
          },
        }),
      }),
    ]);

    const card = document.querySelector(".card") as HTMLElement;

    expect(within(card).getByText("Waiting for replies")).toBeInTheDocument();
    expect(within(card).getByText("waiting on others")).toBeInTheDocument();
  });
});

describe("claims", () => {
  const holder = (
    over: Partial<BranchClaim["holders"][number]> = {},
  ): BranchClaim["holders"][number] => ({
    holder: "s1",
    kind: "agent",
    state: "working",
    link: { label: "Open session", href: "claude://claude.ai/epitaxy/abc" },
    age: { text: "5m", since: null },
    stale: false,
    ...over,
  });
  const claimedStatus = withLaneStates(
    pr({
      next: {
        label: "With an agent",
        who: "agent",
        kind: "claimed",
        would_be: {
          label: "Resolve comments",
          who: "you",
          kind: "resolve_comments",
        },
      },
    }),
    laneState("claim", "claim_agent_worktree", undefined, "s1: working"),
  );

  test("a working holder's chip says what it is running, and an idle one only on hover", () => {
    const running = {
      tool: "Bash",
      detail: "pnpm test --run",
      since: "2026-10-08T11:00:00Z",
      open: true,
    };
    showCards([
      branch(1, "devon/a", {
        status: pr(),
        claim: { holders: [holder({ activity: running })] },
      }),
      branch(1, "devon/b", {
        status: pr(),
        claim: {
          holders: [
            holder({
              holder: "s2",
              state: "idle",
              activity: { ...running, open: false },
            }),
          ],
        },
      }),
    ]);

    const chips = [
      ...document.querySelectorAll(".claim-chip"),
    ] as HTMLElement[];

    expect(chips[0].textContent).toContain(
      "agent working · Bash: pnpm test --run",
    );
    expect(chips[0].title).toContain("Running Bash: pnpm test --run");
    expect(chips[1].textContent).toBe("agent idle");
    expect(chips[1].title).toContain("Last ran Bash: pnpm test --run");
  });

  test("a claimed branch says With an agent, what it would be, and links the session", () => {
    showCards([
      branch(1, "devon/a", {
        status: claimedStatus,
        claim: { holders: [holder()] },
      }),
    ]);

    const found = slotsOf("devon/a");

    expect(found.next[2]).toContain("With an agent");
    expect(found.next[2]).toContain("would be: Resolve comments");
    // The holders are the claim lane's slot, not Next's.
    expect(found.next[2]).not.toContain("agent working");
    expect(found.claim[2]).toContain("Agent session (worktree)");
    expect(found.claim[2]).toContain("agent working");
    expect(screen.getByRole("link", { name: "agent working" })).toHaveAttribute(
      "href",
      "claude://claude.ai/epitaxy/abc",
    );
  });

  test("an idle or blocked holder is a chip and leaves the next action alone", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr(),
        claim: { holders: [holder({ state: "idle" })] },
      }),
      branch(1, "devon/b", {
        status: pr(),
        claim: { holders: [holder({ state: "blocked", holder: "s2" })] },
      }),
    ]);

    expect(slotsOf("devon/a").next[2]).toContain("Request review");
    expect(slotsOf("devon/a").claim[2]).toContain("agent idle");
    expect(slotsOf("devon/b").claim[2]).toContain("agent blocked on you");
  });

  test("a stale holder is flagged and a human claim says whose it is", () => {
    showCards([
      branch(1, "devon/a", {
        status: claimedStatus,
        claim: { holders: [holder({ stale: true })] },
      }),
      branch(1, "devon/b", {
        status: claimedStatus,
        claim: {
          holders: [
            holder({ kind: "human", holder: "human.devon", link: null }),
          ],
        },
      }),
    ]);

    expect(slotsOf("devon/a").claim[2]).toContain("agent working (stale)");
    expect(slotsOf("devon/b").claim[2]).toContain("claimed by you");
  });

  test("a claims patch moves the card to With an agent while it is shown", () => {
    const { store } = showCards([branch(1, "devon/a", { status: pr() })]);
    expect(slotsOf("devon/a").next[2]).toContain("Request review");

    act(() => {
      store
        .getState()
        .claimsChanged(
          [
            {
              branch_id: "1:devon/a",
              claim: { holders: [holder()] },
              status: claimedStatus,
            },
          ],
          1,
        );
    });

    expect(slotsOf("devon/a").next[2]).toContain("With an agent");
  });
});

describe("a card whose next action is about Slack", () => {
  const configuredSlack = {
    assignee: null,
    bump_due: false,
    last_at: null,
    last_kind: null,
    notice: null,
    posted: false,
    posting: false,
    publishing: false,
    skipped: false,
    thread_link: null,
  };
  const next = (kind: "publish" | "post_slack" | "bump_slack", label: string) =>
    pr({
      pr_number: 8,
      pr: kind === "publish" ? "draft" : "open",
      next: { label, who: "you", kind, would_be: null },
    });

  test.each([
    ["publish", "Publish PR"],
    ["post_slack", "Post in Slack"],
    ["bump_slack", "Bump in Slack"],
  ] as const)(
    "%s is a button that opens the message, and posts nothing by itself",
    async (kind, label) => {
      const fetchMock = vi.fn(async (path: string) => ({
        ok: true,
        status: 200,
        json: async () => ({
          kind: kind === "bump_slack" ? "bump" : "post",
          groups: [
            {
              channel: {
                id: path === "/api/slack/draft" ? "DTEST" : "?",
                name: null,
              },
              text: "the message",
              assignee: null,
              candidates: [],
              prs: [
                {
                  repo: "o/r",
                  number: 8,
                  url: "https://github.com/o/r/pull/8",
                  title: "A change",
                  additions: 1,
                  deletions: 1,
                  branch_id: "1:a",
                  channel: "DTEST",
                  assignee: null,
                  included: true,
                  pr: "open",
                  ci: "success",
                  review: "requested",
                  open_comments: 0,
                  has_conflicts: false,
                  next: null,
                  needs_publish: true,
                },
              ],
            },
          ],
          channels: [{ id: "DTEST", name: null }],
          thread_ts: null,
          thread_link: null,
        }),
      }));
      vi.stubGlobal("fetch", fetchMock);
      try {
        showCards([
          branch(1, "devon/a", {
            status: next(kind, label),
            ...(kind === "publish" || kind === "post_slack"
              ? { slack: configuredSlack }
              : {}),
          }),
        ]);

        const buttonLabel = kind === "bump_slack" ? label : "Publish PR";
        act(() => screen.getByRole("button", { name: buttonLabel }).click());

        expect(
          await screen.findByRole("dialog", {
            name:
              kind === "bump_slack" ? label : "Publish PR and post in Slack",
          }),
        ).toBeInTheDocument();
        expect(
          await screen.findByDisplayValue("the message"),
        ).toBeInTheDocument();
        expect(fetchMock.mock.calls.map(([called]) => called)).toEqual([
          "/api/slack/draft",
        ]);
      } finally {
        vi.unstubAllGlobals();
      }
    },
  );

  test("a draft can be published while another action, such as fixing CI, comes first", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({
          pr_number: 8,
          pr: "draft",
          ci: "failed",
          next: {
            label: "Fix / re-run CI",
            who: "you",
            kind: "fix_ci",
            would_be: null,
          },
        }),
        slack: configuredSlack,
      }),
    ]);

    expect(screen.getByText("Fix / re-run CI")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Publish PR" })).toBeEnabled();
  });

  test("a draft whose review is not finished reads Review, a link to the Review tab, and has no Publish PR button", () => {
    const { store } = showCards([
      branch(1, "devon/a", {
        status: pr({
          pr_number: 8,
          pr: "draft",
          review_pending: true,
          next: { label: "Review", who: "you", kind: "review", would_be: null },
        }),
        parent: "main",
        slack: configuredSlack,
      }),
    ]);

    expect(screen.queryByRole("button", { name: "Publish PR" })).toBeNull();
    const next = within(
      document.querySelector<HTMLElement>('[data-slot="next"]') as HTMLElement,
    );
    fireEvent.click(next.getByRole("link", { name: "Review" }));
    expect(store.getState().view).toMatchObject({
      view: "review",
      repo: "1",
      base: "main",
      head: "devon/a",
    });
  });

  test("a draft whose review is not finished has no Publish PR button even when CI comes first", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({
          pr_number: 8,
          pr: "draft",
          ci: "failed",
          review_pending: true,
          next: {
            label: "Fix / re-run CI",
            who: "you",
            kind: "fix_ci",
            would_be: null,
          },
        }),
        slack: configuredSlack,
      }),
    ]);

    expect(screen.queryByRole("button", { name: "Publish PR" })).toBeNull();
  });

  test("an open PR with failing CI has no Publish PR button", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({
          pr_number: 8,
          pr: "open",
          ci: "failed",
          next: {
            label: "Fix / re-run CI",
            who: "you",
            kind: "fix_ci",
            would_be: null,
          },
        }),
        slack: configuredSlack,
      }),
    ]);

    expect(screen.queryByRole("button", { name: "Publish PR" })).toBeNull();
  });

  test("a draft without Slack configuration keeps the GitHub-only publish action", () => {
    showCards([
      branch(1, "devon/a", { status: next("publish", "Publish PR in GitHub") }),
    ]);

    expect(screen.queryByRole("button", { name: "Publish PR" })).toBeNull();
    expect(screen.getByText("Publish PR in GitHub")).toBeInTheDocument();
  });
});

describe("a card waiting on CI that can be queued to merge", () => {
  const waiting = pr({
    pr_number: 8,
    ci: "running",
    review: "approved",
    next: {
      label: "Waiting on CI",
      who: "ci",
      kind: "wait_ci",
      would_be: null,
    },
  });
  // The merge queue lane's state that goes with the queue's info.
  const idle = withLaneStates(waiting, laneState("merge_queue", "merge_idle"));
  const queued = withLaneStates(
    waiting,
    laneState("merge_queue", "merge_queued"),
  );
  const queueInfo = (over: Partial<MergeQueueInfo>): MergeQueueInfo => ({
    can_queue: false,
    queued: false,
    merging: false,
    queued_at: null,
    paused_until: null,
    notice: null,
    ...over,
  });
  const answer = (result: { ok: boolean; status?: number; body?: unknown }) => {
    const fetchMock = vi.fn(async (...args: [string, RequestInit?]) => {
      void args;
      return {
        ok: result.ok,
        status: result.status ?? 200,
        json: async () => result.body ?? {},
      };
    });
    vi.stubGlobal("fetch", fetchMock);
    return fetchMock;
  };

  test("offers to merge it when CI passes, and queues it when pressed", async () => {
    const fetchMock = answer({ ok: true, body: queueInfo({ queued: true }) });
    showCards([
      branch(1, "devon/a", {
        status: idle,
        merge_queue: queueInfo({ can_queue: true }),
      }),
    ]);

    expect(slotsOf("devon/a").merge_queue).toEqual([
      "Merge queue",
      "na",
      "Not queued Merge when ready",
    ]);
    await act(async () => {
      screen.getByRole("button", { name: "Merge when ready" }).click();
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/merge/queue");
    expect(JSON.parse(String(init?.body))).toEqual({ id: "1:devon/a" });
  });

  test("a PR that cannot be queued offers nothing", () => {
    showCards([branch(1, "devon/a", { status: waiting, merge_queue: null })]);

    expect(
      screen.queryByRole("button", { name: "Merge when ready" }),
    ).toBeNull();
  });

  test("a queued PR says when the queue resumes while it is paused", () => {
    const resume = new Date();
    resume.setDate(resume.getDate() + 1);
    resume.setHours(8, 0, 0, 0);
    showCards([
      branch(1, "devon/a", {
        status: queued,
        merge_queue: queueInfo({
          queued: true,
          paused_until: resume.toISOString(),
        }),
      }),
    ]);

    expect(screen.getByText(/^Paused until .*8:00/)).toBeInTheDocument();
  });

  test("a queued PR says nothing about a pause when the queue is running", () => {
    showCards([
      branch(1, "devon/a", {
        status: queued,
        merge_queue: queueInfo({ queued: true }),
      }),
    ]);

    expect(screen.queryByText(/Paused until/)).toBeNull();
  });

  test("a queued PR says so and can be taken off the queue", async () => {
    const fetchMock = answer({ ok: true, status: 204 });
    showCards([
      branch(1, "devon/a", {
        status: queued,
        merge_queue: queueInfo({ queued: true }),
      }),
    ]);

    expect(slotsOf("devon/a").merge_queue).toEqual([
      "Merge queue",
      "ok",
      "Queued to merge Queued: merges when ready Cancel",
    ]);
    expect(screen.getByText("Queued: merges when ready")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Merge when ready" }),
    ).toBeNull();
    await act(async () => {
      screen.getByRole("button", { name: "Cancel" }).click();
    });

    expect(fetchMock.mock.calls[0][0]).toBe("/api/merge/unqueue");
  });

  test("a refusal from the server is shown", async () => {
    answer({
      ok: false,
      status: 409,
      body: { detail: "Only a PR that is approved can be queued." },
    });
    showCards([
      branch(1, "devon/a", {
        status: idle,
        merge_queue: queueInfo({ can_queue: true }),
      }),
    ]);

    await act(async () => {
      screen.getByRole("button", { name: "Merge when ready" }).click();
    });

    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Only a PR that is approved can be queued.",
    );
  });

  test("why a PR was taken off the queue is shown on its card", () => {
    const failed = withLaneStates(
      pr({
        pr_number: 8,
        ci: "failed",
        next: {
          label: "Fix / re-run CI",
          who: "you",
          kind: "fix_ci",
          would_be: null,
        },
      }),
      laneState("merge_queue", "merge_idle"),
    );
    showCards([
      branch(1, "devon/a", {
        status: failed,
        merge_queue: queueInfo({
          notice: "Taken off the merge queue: its CI failed.",
        }),
      }),
    ]);

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Taken off the merge queue: its CI failed.",
    );
  });

  test("once its CI has passed a queued PR reads Merging, not a Merge button", () => {
    const ready = withLaneStates(
      pr({
        pr_number: 8,
        review: "approved",
        next: { label: "Merge", who: "you", kind: "merge" },
      }),
      laneState("merge_queue", "merge_queued", "Merging…"),
    );
    showCards([
      branch(1, "devon/a", {
        status: ready,
        merge_queue: queueInfo({ queued: true, merging: true }),
      }),
    ]);

    // The merge queue lane says it, in its own slot; Next keeps no button to press twice.
    expect(
      within(
        document.querySelector('[data-slot="merge_queue"]') as HTMLElement,
      ).getByText("Merging…"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Merge" })).toBeNull();
  });

  test("a status event with the queue standing updates the card", () => {
    const { store } = showCards([
      branch(1, "devon/a", { status: waiting, merge_queue: null }),
    ]);

    act(() =>
      store
        .getState()
        .statusChanged(
          "1:devon/a",
          idle,
          1,
          undefined,
          queueInfo({ can_queue: true }),
        ),
    );
    expect(
      screen.getByRole("button", { name: "Merge when ready" }),
    ).toBeInTheDocument();

    act(() =>
      store.getState().statusChanged("1:devon/a", waiting, 2, undefined, null),
    );
    expect(
      screen.queryByRole("button", { name: "Merge when ready" }),
    ).toBeNull();
  });
});

describe("a card while a message is posted in the background", () => {
  const next = pr({
    pr_number: 8,
    pr: "open",
    next: {
      label: "Post in Slack",
      who: "you",
      kind: "post_slack",
      would_be: null,
    },
  });
  const slackInfo = (over: Partial<SlackInfo>): SlackInfo => ({
    posted: false,
    last_kind: null,
    last_at: null,
    bump_due: false,
    posting: false,
    publishing: false,
    skipped: false,
    notice: null,
    thread_link: null,
    assignee: null,
    ...over,
  });
  // The Slack lane's state that goes with the Slack info.
  const slackState = (
    status: LoadedStatus,
    kind: "slack_posted" | "slack_not_posted" | "slack_skipped",
  ) => withLaneStates(status, laneState("slack", kind));

  test("the button says it is publishing and the status says the Slack post is in progress", () => {
    showCards([
      branch(1, "devon/a", {
        status: slackState(next, "slack_not_posted"),
        slack: slackInfo({ posting: true }),
      }),
    ]);

    expect(
      screen.getByRole("button", { name: "Publishing PR…" }),
    ).toBeDisabled();
    expect(slotsOf("devon/a").slack[2]).toBe("Not posted Posting in Slack…");
  });

  test("a failed post says why on the card and the button is there to try again", () => {
    showCards([
      branch(1, "devon/a", {
        status: slackState(next, "slack_not_posted"),
        slack: slackInfo({ notice: "Posting in Slack failed: timed out" }),
      }),
    ]);

    expect(screen.getByRole("button", { name: "Publish PR" })).toBeEnabled();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Posting in Slack failed: timed out",
    );
  });

  test("a posted PR's status links to its thread", () => {
    showCards([
      branch(1, "devon/a", {
        status: slackState(pr({ pr_number: 8, pr: "open" }), "slack_posted"),
        slack: slackInfo({
          posted: true,
          last_kind: "post",
          last_at: new Date(NOW - 3600_000).toISOString(),
          thread_link: "https://s.slack.com/archives/C1/p1",
        }),
      }),
    ]);

    expect(
      screen.getByRole("link", { name: "Shared in Slack" }),
    ).toHaveAttribute("href", "https://s.slack.com/archives/C1/p1");
    expect(slotsOf("devon/a").slack).toEqual([
      "Slack",
      "ok",
      "Shared in Slack Posted in Slack",
    ]);
  });
});

describe("a card with a question for the user", () => {
  test("its Decisions lane holds a button that opens the questions", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => ({ decisions: [] }),
      })),
    );
    const deciding = withLaneStates(
      pr({
        pr_number: 8,
        pr: "open",
        next: {
          label: "Deciding",
          who: "you",
          kind: "deciding",
          would_be: { label: "Fix / re-run CI", who: "you", kind: "fix_ci" },
        },
      }),
      laneState("decision", "decision_pending"),
    );
    showCards([branch(1, "devon/a", { status: deciding })]);

    // Next keeps its pill; the button is the Decisions lane's.
    expect(slotsOf("devon/a").next[2]).toContain("would be: Fix / re-run CI");
    expect(
      within(
        document.querySelector('[data-slot="next"]') as HTMLElement,
      ).queryByRole("button"),
    ).toBeNull();
    expect(slotsOf("devon/a").decision[2]).toBe(
      "Waiting for your decision Answer",
    );
    fireEvent.click(
      within(
        document.querySelector('[data-slot="decision"]') as HTMLElement,
      ).getByRole("button", { name: "Answer" }),
    );

    expect(
      await screen.findByRole("dialog", { name: "Decisions" }),
    ).toBeInTheDocument();
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe(
      "/api/decisions?id=1%3Adevon%2Fa",
    );
    vi.unstubAllGlobals();
  });
});

describe("a card with a validated branch and no PR", () => {
  const personalReview = (): LoadedStatus =>
    withLaneStates(
      pr({
        pr: "none",
        pr_number: null,
        pr_url: null,
        ci: "none",
        review: "none",
        merge: "none",
        next: {
          label: "Personal review",
          who: "you",
          kind: "personal_review",
          would_be: null,
        },
      }),
      laneState("personal_review", "personal_review_waiting"),
    );
  const validation = (over: Partial<CardValidation> = {}): CardValidation => ({
    can_validate: true,
    validated: true,
    result: "pass",
    opening_pr: false,
    notice: null,
    ...over,
  });
  const withValidation = (v: CardValidation) => {
    const { store } = showCards([
      branch(1, "devon/a", { status: personalReview(), parent: "main" }),
    ]);
    act(() =>
      store
        .getState()
        .extrasChanged(
          cardExtras(
            branchExtras("1:devon/a", {
              agent: { ...branchExtras("1:devon/a").agent, validation: v },
            }),
          ),
        ),
    );
    return store;
  };

  test("its Personal review lane holds a link that opens the Review view of the branch", () => {
    const store = withValidation(validation());

    // Next keeps its pill; the link is the lane's.
    expect(slotsOf("devon/a").next[2]).toContain("Personal review");
    expect(
      within(
        document.querySelector<HTMLElement>(
          '[data-slot="next"]',
        ) as HTMLElement,
      ).queryByRole("link"),
    ).toBeNull();
    fireEvent.click(
      within(
        document.querySelector<HTMLElement>(
          '[data-slot="personal_review"]',
        ) as HTMLElement,
      ).getByRole("link", {
        name: "Review the changes",
      }),
    );

    expect(store.getState().view).toMatchObject({
      view: "review",
      repo: "1",
      base: "main",
      head: "devon/a",
    });
  });

  test("while its PR is being opened, the lane says so instead", () => {
    withValidation(validation({ opening_pr: true }));

    expect(slotsOf("devon/a").personal_review[2]).toBe("Validated Opening PR…");
    expect(
      screen.queryByRole("link", { name: "Review the changes" }),
    ).toBeNull();
  });

  test("the Agent group offers Validate again, says what the run found, and starts one by hand", async () => {
    const fetchMock = vi.fn(async () => ({
      ok: true,
      status: 202,
      json: async () => ({ starting: true }),
    }));
    vi.stubGlobal("fetch", fetchMock);
    withValidation(validation({ result: "fail" }));

    expect(slotsOf("devon/a").agent_status[2]).toContain(
      "the agent would ask for changes",
    );
    fireEvent.click(screen.getByRole("button", { name: "Validate again" }));

    await waitFor(() => expect(fetchMock).toHaveBeenCalled());
    const [url, init] = fetchMock.mock.calls[0] as unknown as [
      string,
      RequestInit,
    ];
    expect(url).toBe("/api/agents/validate");
    expect(JSON.parse(String(init.body))).toEqual({ id: "1:devon/a" });
    vi.unstubAllGlobals();
  });

  test("a task that has a PR has no Validate button", () => {
    withValidation(validation({ can_validate: false, validated: false }));

    expect(screen.queryByRole("button", { name: /Validate/ })).toBeNull();
  });
});

describe("a card's Refresh button", () => {
  test("each card has one, and it refreshes only that card's PR", async () => {
    const sent: unknown[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init: RequestInit) => {
        sent.push(JSON.parse(String(init.body)));
        return {
          ok: true,
          status: 202,
          json: async () => ({ refreshing: true }),
        };
      }),
    );
    const open = pr({ pr_number: 8, pr: "open" });
    showCards([
      branch(1, "devon/a", { status: open }),
      branch(1, "devon/b", { status: open }),
    ]);

    const buttons = screen.getAllByRole("button", { name: "Refresh" });
    expect(buttons).toHaveLength(2);
    fireEvent.click(buttons[1]);

    await waitFor(() => expect(sent).toEqual([{ id: "1:devon/b" }]));
    vi.unstubAllGlobals();
  });
});

describe("a card's Assigned Review", () => {
  const open = pr({ pr_number: 8, pr: "open" });
  const info = (assignee: string | null): SlackInfo => ({
    posted: assignee !== null,
    last_kind: assignee ? "post" : null,
    last_at: assignee ? new Date(NOW - 3600_000).toISOString() : null,
    bump_due: false,
    posting: false,
    publishing: false,
    skipped: false,
    notice: null,
    thread_link: null,
    assignee,
  });

  test("names who the latest Slack post or bump asked to review it", () => {
    showCards([
      branch(1, "devon/a", { status: open, slack: info("will.james") }),
    ]);

    expect(slotsOf("devon/a").assigned_review).toEqual([
      "Assigned Review",
      "ok",
      "will.james Reassign",
    ]);
  });

  test("says nobody is assigned until it is posted", () => {
    showCards([branch(1, "devon/a", { status: open, slack: info(null) })]);

    expect(slotsOf("devon/a").assigned_review).toEqual([
      "Assigned Review",
      "na",
      "not assigned",
    ]);
  });

  test("has nothing to say when Slack is off", () => {
    showCards([branch(1, "devon/a", { status: open, slack: null })]);

    expect(slotsOf("devon/a").assigned_review).toEqual([
      "Assigned Review",
      "na",
      "–",
    ]);
  });

  test("follows a bump to the person asked then", () => {
    const { store } = showCards([
      branch(1, "devon/a", { status: open, slack: info("patrick.yost") }),
    ]);

    act(() =>
      store.getState().statusChanged("1:devon/a", open, 1, info("will.james")),
    );

    expect(slotsOf("devon/a").assigned_review[2]).toBe("will.james Reassign");
  });

  describe("Reassign", () => {
    const reassign = () => screen.queryByRole("button", { name: "Reassign" });

    test("a posted open PR can be reassigned, before a bump is due", () => {
      showCards([
        branch(1, "devon/a", { status: open, slack: info("will.james") }),
      ]);

      expect(reassign()).toBeInTheDocument();
    });

    test("a very long login keeps the button, and the name carries its full login as a title", () => {
      const login =
        "alan.andradecestelos-with-a-very-long-login-name-1234567890";
      showCards([branch(1, "devon/a", { status: open, slack: info(login) })]);

      expect(reassign()).toBeInTheDocument();
      expect(screen.getByTitle(login)).toHaveClass("assignee-name");
    });

    test("a draft PR can be reassigned too", () => {
      showCards([
        branch(1, "devon/a", {
          status: pr({ pr_number: 8, pr: "draft" }),
          slack: info("will.james"),
        }),
      ]);

      expect(reassign()).toBeInTheDocument();
    });

    test("a PR that is not posted, being posted, or no longer open has nothing to reassign", () => {
      showCards([
        branch(1, "devon/a", { status: open, slack: info(null) }),
        branch(1, "devon/b", {
          status: open,
          slack: { ...info("will.james"), posting: true },
        }),
        branch(1, "devon/c", {
          status: pr({ pr_number: 9, pr: "merged" }),
          slack: info("will.james"),
        }),
      ]);

      expect(reassign()).toBeNull();
    });

    test("it opens the reassignment message to confirm", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async () => ({
          ok: false,
          status: 409,
          json: async () => ({ detail: "nothing here" }),
        })),
      );
      showCards([
        branch(1, "devon/a", { status: open, slack: info("will.james") }),
      ]);

      fireEvent.click(screen.getByRole("button", { name: "Reassign" }));

      expect(await screen.findByRole("alert")).toHaveTextContent(
        "nothing here",
      );
      expect(
        JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body)),
      ).toEqual({
        id: "1:devon/a",
        assignee_id: null,
        reassign: true,
      });
      vi.unstubAllGlobals();
    });
  });

  test("the old Reviewers slot is gone", () => {
    showCards([
      branch(1, "devon/a", { status: open, slack: info("will.james") }),
    ]);

    expect(slotsOf("devon/a").reviewers).toBeUndefined();
  });
});

describe("a card's Slack fields", () => {
  const open = pr({ pr_number: 8, pr: "open" });
  const slackState = (
    status: LoadedStatus,
    kind: "slack_posted" | "slack_not_posted",
  ) => withLaneStates(status, laneState("slack", kind));
  const slackInfo = (over: Partial<SlackInfo>): SlackInfo => ({
    posted: false,
    last_kind: null,
    last_at: null,
    bump_due: false,
    posting: false,
    publishing: false,
    skipped: false,
    notice: null,
    thread_link: null,
    assignee: null,
    ...over,
  });

  test("Slack off, or no PR yet: no Slack slot and a dash for the post age", () => {
    showCards([branch(1, "devon/a", { status: open, slack: null })]);

    const found = slotsOf("devon/a");

    expect(found.slack).toBeUndefined();
    expect(found.slack_age).toEqual(["Post age", "na", "–"]);
  });

  test("a PR not posted says so, muted, and the Next action says to post it", () => {
    showCards([
      branch(1, "devon/a", {
        status: slackState(
          pr({
            pr_number: 8,
            pr: "open",
            next: {
              label: "Post in Slack",
              who: "you",
              kind: "post_slack",
              would_be: null,
            },
          }),
          "slack_not_posted",
        ),
        slack: slackInfo({}),
      }),
    ]);

    const found = slotsOf("devon/a");

    expect(found.slack).toEqual(["Slack", "na", "Not posted"]);
    expect(found.slack_age[2]).toBe("–");
  });

  test("a posted PR says so, and how long ago it was last posted or bumped", () => {
    showCards([
      branch(1, "devon/a", {
        status: slackState(open, "slack_posted"),
        slack: slackInfo({
          posted: true,
          last_kind: "post",
          last_at: new Date(NOW - 5 * 3600_000).toISOString(),
        }),
      }),
      branch(1, "devon/b", {
        status: slackState(open, "slack_posted"),
        slack: slackInfo({
          posted: true,
          last_kind: "bump",
          last_at: new Date(NOW - 2 * DAY).toISOString(),
          bump_due: true,
        }),
      }),
    ]);

    expect(slotsOf("devon/a").slack).toEqual([
      "Slack",
      "ok",
      "Shared in Slack",
    ]);
    expect(slotsOf("devon/a").slack_age).toEqual(["Post age", "ok", "5h"]);
    expect(slotsOf("devon/b").slack).toEqual([
      "Slack",
      "ok",
      "Shared in Slack",
    ]);
    expect(slotsOf("devon/b").slack_age[2]).toBe("2d");
  });

  test("a status event with the Slack standing updates the card", () => {
    const { store } = showCards([
      branch(1, "devon/a", { status: open, slack: null }),
    ]);
    const posted = slackState(open, "slack_posted");

    act(() =>
      store
        .getState()
        .statusChanged(
          "1:devon/a",
          posted,
          1,
          slackInfo({
            posted: true,
            last_kind: "post",
            last_at: new Date(NOW - 3600_000).toISOString(),
          }),
        ),
    );

    expect(slotsOf("devon/a").slack[2]).toBe("Shared in Slack");

    act(() => store.getState().statusChanged("1:devon/a", open, 2, null));

    expect(slotsOf("devon/a").slack).toBeUndefined();
  });

  test("a status event without a Slack field leaves it as it was", () => {
    const posted = slackState(open, "slack_posted");
    const { store } = showCards([
      branch(1, "devon/a", {
        status: posted,
        slack: slackInfo({
          posted: true,
          last_kind: "post",
          last_at: new Date(NOW - 3600_000).toISOString(),
        }),
      }),
    ]);

    act(() => store.getState().statusChanged("1:devon/a", posted, 1));

    expect(slotsOf("devon/a").slack[2]).toBe("Shared in Slack");
  });
});

describe("a PR published without a Slack post", () => {
  const open = pr({
    pr: "open",
    next: {
      label: "Request review",
      who: "you",
      kind: "request_review",
      would_be: null,
    },
  });
  const skipped = withLaneStates(open, laneState("slack", "slack_skipped"));
  const info = (over: Partial<SlackInfo>): SlackInfo => ({
    posted: false,
    last_kind: null,
    last_at: null,
    bump_due: false,
    posting: false,
    publishing: false,
    skipped: true,
    notice: null,
    thread_link: null,
    assignee: null,
    ...over,
  });

  test("says it is not for Slack, as not applicable", () => {
    showCards([branch(1, "devon/a", { status: skipped, slack: info({}) })]);

    expect(slotsOf("devon/a").slack).toEqual(["Slack", "na", "Not for Slack"]);
  });

  test("says Publishing PR… while the publish runs in the background", () => {
    showCards([
      branch(1, "devon/a", {
        status: skipped,
        slack: info({ publishing: true }),
      }),
    ]);

    expect(screen.getByText("Publishing PR…")).toBeInTheDocument();
  });

  test("a publish that failed shows why", () => {
    showCards([
      branch(1, "devon/a", {
        status: withLaneStates(open, laneState("slack", "slack_not_posted")),
        slack: info({
          skipped: false,
          notice: "Publishing PR failed: compress failed",
        }),
      }),
    ]);

    expect(screen.getByRole("alert")).toHaveTextContent("compress failed");
  });
});

describe("a card's agent and spend slots", () => {
  const extras = (
    over: Partial<BranchExtras["agent"]> = {},
    spend: Partial<BranchExtras["spend"]> = {},
  ): BranchExtras => ({
    id: "1:devon/a",
    lanes: [],
    // The agent lane's state is the latest run's.
    lane_states: [
      laneState(
        "agent",
        over.latest_run
          ? (`agent_${over.latest_run.state}` as const)
          : "agent_none",
      ),
    ],
    agent: {
      has_action: true,
      fetch_failure: null,
      from_saved_lookup_seconds: null,
      trigger: "fix_ci",
      issues: [],
      reason: null,
      can_override: false,
      starting: false,
      start_error: null,
      latest_run: null,
      runs: 0,
      recent_runs: over.latest_run ? [over.latest_run] : [],
      validation: {
        can_validate: false,
        validated: false,
        result: null,
        opening_pr: false,
        notice: null,
      },
      ...over,
    },
    spend: {
      interactive_usd: 1.5,
      interactive_unpriced_calls: 0,
      autonomous_usd: 0.05,
      autonomous_runs: 2,
      ...spend,
    },
  });
  const show = (
    data: BranchExtras | null,
    status = pr({ pr_number: 8, ci: "failed" }),
  ) => {
    const { store } = showCards([branch(1, "devon/a", { status })]);
    if (data) {
      act(() => store.getState().extrasChanged(cardExtras(data)));
    }
    return slotsOf("devon/a");
  };

  test("the estimated finish shows the median and p80, with the explanation in its tooltip", () => {
    const found = show({
      ...extras(),
      estimate: {
        known: true,
        stage: "wait_review",
        finish_p50: new Date(NOW + 2 * 86400_000).toISOString(),
        finish_p80: new Date(NOW + 4 * 86400_000).toISOString(),
        overdue: false,
        partial: false,
        level: "reviewer",
        n: 14,
        explanation: "waiting on ann, 2.1 working days in, based on 14 reviews",
        model: "baseline",
      },
    });

    expect(found.estimate).toEqual([
      "Estimated finish",
      "ok",
      "~2d (p50), up to 4d (p80) Models",
    ]);
    expect(
      screen.getByTitle(
        /waiting on ann, 2.1 working days in, based on 14 reviews/,
      ),
    ).toBeInTheDocument();
  });

  test("an estimate with too little history says unknown, not a number", () => {
    const found = show({
      ...extras(),
      estimate: {
        known: false,
        stage: "wait_review",
        finish_p50: null,
        finish_p80: null,
        overdue: false,
        partial: false,
        level: "unknown",
        n: 2,
        explanation:
          "unknown: not enough history (2 of the 5 wait_review stages needed)",
        model: "baseline",
      },
    });

    expect(found.estimate).toEqual([
      "Estimated finish",
      "na",
      "unknown: not enough history Models",
    ]);
  });

  test("a branch an agent may take says what it would do, with a button to run one", () => {
    const found = show(extras());

    expect(found.agent_status[2]).toBe(
      "may fix / re-run ci now Run an agent now",
    );
    expect(found.agent).toEqual(["Agent runs", "na", "No run"]);
    expect(found.agent_latest_runs.slice(1)).toEqual(["na", "–"]);
    expect(found.agent_runs.slice(1)).toEqual(["na", "0"]);
  });

  test("a held-back branch says why, and offers a run only when a person may override it", () => {
    const held = extras({
      trigger: "resolve_comments",
      reason: {
        code: "draft",
        text: "The PR is a draft: agents leave drafts to you.",
        until: null,
      },
      can_override: true,
      starting: false,
      start_error: null,
    });

    const found = show(held);

    expect(found.agent_status[2]).toContain(
      "Resolve comments: The PR is a draft: agents leave drafts to you.",
    );
    expect(
      screen.getByRole("button", { name: "Run an agent anyway" }),
    ).toBeInTheDocument();
  });

  test("a branch an agent is working on says so, with a stop button", () => {
    const working = extras({
      reason: {
        code: "working",
        text: "An agent is working on this now.",
        until: null,
      },
      latest_run: {
        run_id: "r9",
        id: "1:devon/a",
        repo: "api",
        branch: "devon/a",
        trigger: "fix_ci",
        issues: [],
        model: "claude-haiku-5-5",
        state: "running",
        started_at: new Date(NOW - 3 * 60_000).toISOString(),
        ended_at: null,
        turns: 3,
        activity: null,
        cost_usd: 0.0123,
        summary: null,
        error: null,
        result: null,
        work_item_id: null,
      },
      runs: 1,
    });

    const found = show(working);

    expect(found.agent_status[2]).toBe("working Stop");
    expect(found.agent).toEqual([
      "Agent runs",
      "ok",
      "Agent working Fix / re-run CI for 3m, turn 3, $0.0123 so far",
    ]);
    expect(document.querySelector('[data-slot="agent"] .pill')).toHaveClass(
      "tone-accent",
    );
    expect(found.agent_latest_runs[2]).toContain("starting up");
  });

  const workingRun = (activity: string | null) =>
    extras({
      reason: {
        code: "working",
        text: "An agent is working on this now.",
        until: null,
      },
      latest_run: {
        run_id: "r9",
        id: "1:devon/a",
        repo: "api",
        branch: "devon/a",
        trigger: "fix_ci",
        issues: [],
        model: "claude-haiku-5-5",
        state: "running",
        started_at: new Date(NOW - 90_000).toISOString(),
        ended_at: null,
        turns: 7,
        activity,
        cost_usd: 0.05,
        summary: null,
        error: null,
        result: null,
        work_item_id: null,
      },
      runs: 1,
    });

  test("a run that is still working shows what it is doing now", () => {
    const found = show(workingRun("Running: gh run view 123"));

    expect(found.agent_latest_runs[2]).toContain(
      "Now: Running: gh run view 123",
    );
    expect(found.agent[2]).toContain("turn 7");
  });

  test("a run asked for by hand reads starting, not a button, until it has started", () => {
    const found = show(
      extras({ starting: true, reason: null, trigger: "fix_ci" }),
    );

    expect(found.agent_status[2]).toContain("starting…");
    expect(screen.queryByRole("button", { name: /Run an agent/ })).toBeNull();
  });

  test("the run button says it is starting while the request is on its way", async () => {
    let release: () => void = () => undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        await new Promise<void>((resolve) => (release = resolve));
        return {
          ok: true,
          status: 202,
          json: async () => ({ starting: true }),
        };
      }),
    );
    show(extras({ reason: null, trigger: "fix_ci" }));

    act(() => screen.getByRole("button", { name: "Run an agent now" }).click());

    expect(
      await screen.findByRole("button", { name: "Starting…" }),
    ).toBeDisabled();
    release();
    vi.unstubAllGlobals();
  });

  test("why a run asked for by hand did not start is shown on the card", () => {
    const found = show(
      extras({
        reason: {
          code: "claimed",
          text: "A person or an agent session holds this task.",
          until: null,
        },
        can_override: false,
        start_error: "A person or an agent session holds this task.",
      }),
    );

    expect(found.agent_status[2]).toContain("holds this task");
  });

  test("a PR that could not be fetched says so and when it is tried again, not that there is nothing to do", () => {
    const retryAt = new Date(NOW + 600_000).toISOString();
    const found = show(
      extras({
        has_action: false,
        trigger: null,
        fetch_failure: {
          error: "GitHub graphql rate limit exceeded",
          retry_at: retryAt,
        },
      }),
    );

    expect(found.agent_status[2]).toContain(
      "Can't check GitHub: GitHub graphql rate limit exceeded, retrying at ",
    );
    expect(found.agent_status[2]).not.toContain("nothing for an agent to do");
  });

  test("merge conflicts decided on a saved lookup say how old it is, not that GitHub could not be asked", () => {
    const found = show(
      extras({ trigger: "resolve_conflicts", from_saved_lookup_seconds: 750 }),
    );

    expect(found.agent_status[2]).toContain("may resolve conflicts now");
    expect(found.agent_status[2]).toContain("from a saved lookup 13 min old");
    expect(found.agent_status[2]).not.toContain("Can't check GitHub");
  });

  test("a PR that could not be fetched for another reason says it is retried shortly", () => {
    const found = show(
      extras({
        has_action: false,
        trigger: null,
        fetch_failure: { error: "GithubUnavailable: 502", retry_at: null },
      }),
    );

    expect(found.agent_status[2]).toContain(
      "Can't check GitHub: GithubUnavailable: 502, retrying shortly",
    );
  });

  test("the latest run shows its result and the cost of every run on the task", () => {
    const done = extras({
      has_action: false,
      fetch_failure: null,
      from_saved_lookup_seconds: null,
      trigger: null,
      latest_run: {
        run_id: "r1",
        id: "1:devon/a",
        repo: "api",
        branch: "devon/a",
        trigger: "resolve_comments",
        issues: [],
        model: "claude-haiku-5-5",
        state: "succeeded",
        started_at: new Date(NOW - 3600_000).toISOString(),
        ended_at: new Date(NOW - 3000_000).toISOString(),
        turns: 9,
        activity: null,
        cost_usd: 0.0831,
        summary: "Replied to two Copilot threads.",
        error: null,
        result: null,
        work_item_id: null,
      },
      runs: 2,
    });

    const found = show(done);

    expect(found.agent_status[2]).toBe("nothing for an agent to do");
    expect(found.agent_runs).toEqual(["Number of Autonomous Runs", "ok", "2"]);
    expect(found.agent).toEqual([
      "Agent runs",
      "ok",
      "Agent run done Resolve comments",
    ]);
    expect(document.querySelector('[data-slot="agent"] .pill')).toHaveClass(
      "tone-green",
    );
    expect(found.agent_latest_runs[2]).toContain("Resolve comments");
    expect(found.cost).toEqual(["Cost", "ok", "$1.50"]);
    expect(found.agent_cost).toEqual([
      "Autonomous agent cost",
      "ok",
      "$0.0500 over 2 runs",
    ]);
  });

  test("the Runs button opens a dialog to pick a run and read its cost and open its chat", async () => {
    try {
      const run = (
        id: string,
        trigger: "fix_ci" | "resolve_comments",
        cost: number,
        turns: number,
        summary: string,
      ) => ({
        run_id: id,
        id: "1:devon/a",
        repo: "api",
        branch: "devon/a",
        trigger,
        issues: [],
        model: "claude-haiku-5-5",
        state: "succeeded" as const,
        started_at: new Date(
          NOW - (id === "r2" ? 3600_000 : 7200_000),
        ).toISOString(),
        ended_at: new Date(NOW - 3000_000).toISOString(),
        turns,
        cost_usd: cost,
        summary,
        error: null,
        result: null,
        work_item_id: null,
        activity: null,
      });
      const latest = run(
        "r2",
        "resolve_comments",
        0.0831,
        9,
        "Replied to two Copilot threads.",
      );
      const earlier = run("r1", "fix_ci", 0.0213, 4, "Re-ran the flaky job.");
      const found = show(
        extras({
          has_action: false,
          trigger: null,
          latest_run: latest,
          recent_runs: [latest, earlier],
          runs: 2,
        }),
      );
      expect(found.agent_latest_runs[2]).toContain("Resolve comments");
      expect(found.agent_latest_runs[2]).toContain("Fix / re-run CI");

      // The latest run's chat is one link away, with its state.
      expect(screen.getByRole("link", { name: "Open chat" })).toHaveAttribute(
        "href",
        "?view=agents&run=r2",
      );
      expect(
        screen.getByTitle("The state of the latest run of this branch's chat"),
      ).toHaveTextContent("idle");

      // Each run in the list opens the dialog on that run.
      const latestRuns = screen.getByRole("list", { name: "Latest runs" });
      act(() => within(latestRuns).getAllByRole("button")[1].click());

      const dialog = await screen.findByRole("dialog", {
        name: "Agent runs: devon/a",
      });
      // It floats over the page, not inside the card.
      expect(document.querySelector("article")?.contains(dialog)).toBe(false);
      const list = within(dialog).getByRole("list", { name: "Runs" });
      expect(within(list).getAllByRole("button")).toHaveLength(2);
      // The latest run is shown first, with its own fields and conversation.
      const detail = within(dialog).getByRole("region", { name: "Run" });
      expect(within(list).getAllByRole("button")[1]).toHaveAttribute(
        "aria-current",
        "true",
      );
      expect(within(detail).getByText("$0.0213")).toBeInTheDocument();

      act(() => within(list).getAllByRole("button")[0].click());
      expect(within(detail).getByText("$0.0831")).toBeInTheDocument();
      expect(within(detail).getByText("Resolve comments")).toBeInTheDocument();
      expect(
        within(detail).getByRole("link", { name: "Chat" }),
      ).toHaveAttribute("href", "?view=agents&run=r2");

      act(() => within(list).getAllByRole("button")[1].click());

      expect(within(detail).getByText("$0.0213")).toBeInTheDocument();
      expect(within(detail).getByText("4")).toBeInTheDocument();
      expect(within(detail).getByText("Fix / re-run CI")).toBeInTheDocument();
      expect(
        within(detail).getByRole("link", { name: "Chat" }),
      ).toHaveAttribute("href", "?view=agents&run=r1");
      expect(within(list).getAllByRole("button")[1]).toHaveAttribute(
        "aria-current",
        "true",
      );

      act(() => within(dialog).getByRole("button", { name: "Close" }).click());
      expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  test("without extras the slots say they are loading", () => {
    const found = show(null);

    expect(found.agent_status.slice(1)).toEqual(["na", "loading agent info…"]);
    expect(found.agent.slice(1)).toEqual(["na", "loading agent info…"]);
    expect(found.cost.slice(1)).toEqual(["na", "loading spend…"]);
  });
});

describe("a card whose next action is Merge", () => {
  const ready = pr({
    pr_number: 8,
    review: "approved",
    next: { label: "Merge", who: "you", kind: "merge" },
  });
  const merge = (result: { merging: boolean } | Error) => {
    const fetchMock = vi.fn(async (...args: [string, RequestInit?]) => {
      void args;
      if (result instanceof Error)
        return {
          ok: false,
          status: 409,
          json: async () => ({ detail: result.message }),
        };
      return { ok: true, status: 202, json: async () => result };
    });
    vi.stubGlobal("fetch", fetchMock);
    const confirm = vi.fn(() => true);
    vi.stubGlobal("confirm", confirm);
    showCards([branch(1, "devon/a", { status: ready })]);
    return { fetchMock, confirm };
  };
  const mergePosts = (fetchMock: ReturnType<typeof merge>["fetchMock"]) =>
    fetchMock.mock.calls.filter(([url]) => url === "/api/merge");
  const openDialog = async () => {
    await act(async () => {
      screen.getByRole("button", { name: "Merge" }).click();
    });
    return screen.findByRole("dialog", { name: "Merge PR #8" });
  };

  test("shows Merge as a button, not a pill", () => {
    merge({ merging: true });

    const card = document.querySelector(
      'article[data-id="1:devon/a"]',
    ) as HTMLElement;
    expect(
      within(card).getByRole("button", { name: "Merge" }),
    ).toBeInTheDocument();
    expect(
      card.querySelector('[data-slot="next"] .pill:not(.pill-button)'),
    ).toBeNull();
  });

  test("other next actions stay pills", () => {
    showCards([branch(1, "devon/a", { status: pr({ pr_number: 8 }) })]);

    const card = document.querySelector(
      'article[data-id="1:devon/a"]',
    ) as HTMLElement;
    expect(within(card).queryByRole("button", { name: "Merge" })).toBeNull();
    expect(card.querySelector('[data-slot="next"] .pill')).not.toBeNull();
  });

  test("pressing it opens a dialog, not the browser's confirm box, and merges nothing yet", async () => {
    const { fetchMock, confirm } = merge({ merging: true });

    const dialog = await openDialog();

    expect(within(dialog).getByText(/Squash-merge PR #8/)).toBeInTheDocument();
    expect(confirm).not.toHaveBeenCalled();
    expect(mergePosts(fetchMock)).toHaveLength(0);
  });

  test("confirming in the dialog lands the PR and closes it", async () => {
    const { fetchMock } = merge({ merging: true });
    const dialog = await openDialog();

    await act(async () => {
      within(dialog).getByRole("button", { name: "Merge" }).click();
    });

    const [posted] = mergePosts(fetchMock);
    expect(posted[1]?.method).toBe("POST");
    expect(JSON.parse(String(posted[1]?.body))).toEqual({ id: "1:devon/a" });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
  });

  test("cancelling lands nothing and closes the dialog", async () => {
    const { fetchMock } = merge({ merging: true });
    const dialog = await openDialog();

    await act(async () => {
      within(dialog).getByRole("button", { name: "Cancel" }).click();
    });

    expect(mergePosts(fetchMock)).toHaveLength(0);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  test("a merge that fails in the background leaves toolbelt's output on the card", () => {
    merge({ merging: true });
    const failed = {
      can_queue: false,
      queued: false,
      merging: false,
      queued_at: null,
      paused_until: null,
      notice: "The merge failed: GraphQL: not mergeable",
    };
    showCards([
      branch(1, "devon/f", {
        status: withLaneStates(ready, laneState("merge_queue", "merge_idle")),
        merge_queue: failed,
      }),
    ]);

    expect(
      screen
        .getAllByRole("alert")
        .some((el) =>
          el.textContent?.includes("The merge failed: GraphQL: not mergeable"),
        ),
    ).toBe(true);
  });

  test("a merge in progress reads Merging, with no button to press twice", () => {
    merge({ merging: true });
    const merging = {
      can_queue: false,
      queued: false,
      merging: true,
      queued_at: null,
      paused_until: null,
      notice: null,
    };
    const status = withLaneStates(
      ready,
      laneState("merge_queue", "merge_queued", "Merging…"),
    );
    showCards([branch(1, "devon/b", { status, merge_queue: merging })]);

    expect(screen.getAllByText("Merging…").length).toBeGreaterThan(0);
    const card = document.querySelector(
      'article[data-id="1:devon/b"]',
    ) as HTMLElement;
    expect(within(card).queryByRole("button", { name: "Merge" })).toBeNull();
  });

  test("a refusal from the server is shown too", async () => {
    merge(
      new Error("Nothing to merge: the branch's next action is not Merge."),
    );
    const dialog = await openDialog();

    await act(async () => {
      within(dialog).getByRole("button", { name: "Merge" }).click();
    });

    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "Nothing to merge",
    );
  });
});

describe("a card of a repo that may merge without review", () => {
  const request = pr({
    pr_number: 8,
    next: {
      label: "Request review",
      who: "you",
      kind: "request_review",
      would_be: null,
    },
  });
  const card = () =>
    document.querySelector('article[data-id="1:devon/a"]') as HTMLElement;

  test("keeps its next action and also offers Merge when the flag is set", () => {
    showCards([
      branch(1, "devon/a", {
        status: { ...request, can_merge_without_review: true },
      }),
    ]);

    expect(
      within(card()).getByRole("button", { name: "Merge" }),
    ).toBeInTheDocument();
    expect(within(card()).getByText("Request review")).toBeInTheDocument();
  });

  test("offers no Merge without the flag", () => {
    showCards([branch(1, "devon/a", { status: request })]);

    expect(within(card()).queryByRole("button", { name: "Merge" })).toBeNull();
  });

  test("reads Merging, with no button, while the merge runs", () => {
    const merging = {
      can_queue: false,
      queued: false,
      merging: true,
      queued_at: null,
      paused_until: null,
      notice: null,
    };
    const status = withLaneStates(
      { ...request, can_merge_without_review: true },
      laneState("merge_queue", "merge_queued", "Merging…"),
    );
    showCards([branch(1, "devon/a", { status, merge_queue: merging })]);

    expect(within(card()).queryByRole("button", { name: "Merge" })).toBeNull();
    expect(within(card()).getAllByText("Merging…").length).toBeGreaterThan(0);
  });
});

describe("a repo the user administers whose webhook is not working", () => {
  const badge = (id = "1:devon/a"): HTMLElement | null =>
    document.querySelector(`article[data-id="${id}"] .hook-problem`);

  test("is flagged on its cards, with why on hover, and the flag goes when it is fixed", () => {
    const { store } = showCards(
      [branch(1, "devon/a", { status: pr({ pr_number: 8 }) })],
      { search: "?done=1" },
    );
    expect(badge()).toBeNull();

    act(() =>
      store
        .getState()
        .webhooksChanged([
          {
            repo_id: 1,
            state: "blocked",
            problem:
              "GitHub allows one forwarded webhook per repo, and this one is taken.",
          },
        ]),
    );

    expect(badge()).toHaveTextContent("webhook blocked");
    expect(badge()).toHaveAttribute(
      "title",
      "You administer this repo, but its webhook is not working: GitHub allows one forwarded webhook per repo, and this one is taken.",
    );

    act(() => store.getState().webhooksChanged([]));

    expect(badge()).toBeNull();
  });

  test("says when the webhook is claimed by a forwarder outside toolbelt, and when the forwarder is just off", () => {
    const { store } = showCards(
      [branch(1, "devon/a", { status: pr({ pr_number: 8 }) })],
      { search: "?done=1" },
    );

    act(() =>
      store
        .getState()
        .webhooksChanged([
          {
            repo_id: 1,
            state: "claimed",
            problem:
              "Another forwarder, not started by toolbelt, is connected to this repo's webhook.",
          },
        ]),
    );
    expect(badge()).toHaveTextContent("webhook claimed elsewhere");
    expect(badge()).toHaveAttribute(
      "title",
      expect.stringContaining("not started by toolbelt"),
    );

    act(() =>
      store
        .getState()
        .webhooksChanged([
          { repo_id: 1, state: "failed", problem: "Forwarding stopped: x" },
        ]),
    );
    expect(badge()).toHaveTextContent("webhook off");
  });

  test("is not flagged on the cards of another repo", () => {
    const { store } = showCards(
      [branch(1, "devon/a", { status: pr({ pr_number: 8 }) })],
      { search: "?done=1" },
    );

    act(() =>
      store
        .getState()
        .webhooksChanged([
          { repo_id: 2, state: "failed", problem: "Forwarding stopped: x" },
        ]),
    );

    expect(badge()).toBeNull();
  });
});

describe("a card says how old its data is", () => {
  const fresh = (ageMs: number | null, status = pr({ pr_number: 8 })) => {
    const { store } = showCards([branch(1, "devon/a", { status })], {
      search: "?done=1",
    });
    store.getState().extrasChanged({
      branches: [],
      agents_decided_at: new Date(NOW - 3_000).toISOString(),
      spend_read_at: new Date(NOW - 45_000).toISOString(),
    });
    store
      .getState()
      .refreshed(
        1,
        ageMs === null
          ? []
          : [
              {
                branch_id: "1:devon/a",
                fetched_at: new Date(NOW - ageMs).toISOString(),
                error: null,
              },
            ],
      );
  };
  const pill = (group: string): HTMLElement =>
    document.querySelector(
      `article[data-id="1:devon/a"] .g-${group} .fresh`,
    ) as HTMLElement;

  test("each box counts the seconds since its own data was read", () => {
    act(() => fresh(40_000));

    expect(pill("pr")).toHaveTextContent("updated 40s ago");
    expect(pill("pr")).not.toHaveClass("stale");
    // The Agent box shows two: the agents' last decision, and the last read of
    // the transcripts for spend; neither is as old as the page's last request.
    const [decided, spend] = document.querySelectorAll(
      `article[data-id="1:devon/a"] .g-agent .fresh`,
    );
    expect(decided).toHaveTextContent("updated 3s ago");
    expect(spend).toHaveTextContent("updated 45s ago");
  });

  test("it goes amber when the lookup is overdue, and says so before the first one", () => {
    act(() => fresh(5 * 60_000));
    expect(pill("pr")).toHaveTextContent("updated 300s ago");
    expect(pill("pr")).toHaveClass("stale");
  });

  test("a failed lookup keeps the last good data, with its age and why it failed", () => {
    const { store } = showCards(
      [branch(1, "devon/a", { status: pr({ pr_number: 8 }) })],
      { search: "?done=1" },
    );
    act(() =>
      store.getState().refreshed(1, [
        {
          branch_id: "1:devon/a",
          fetched_at: new Date(NOW - 600_000).toISOString(),
          error: "GitHub graphql rate limit exceeded",
        },
      ]),
    );

    expect(pill("pr")).toHaveTextContent(
      "updated 600s ago (GitHub graphql rate limit exceeded)",
    );
    expect(pill("pr")).toHaveClass("stale");
    expect(pill("pr")).toHaveAttribute(
      "title",
      expect.stringContaining("Latest attempt failed"),
    );

    act(() =>
      store
        .getState()
        .refreshed(2, [
          {
            branch_id: "1:devon/a",
            fetched_at: new Date(NOW).toISOString(),
            error: null,
          },
        ]),
    );

    expect(pill("pr")).toHaveTextContent("updated 0s ago");
    expect(pill("pr")).not.toHaveClass("stale");
  });

  test("a branch that was never looked up says why", () => {
    const { store } = showCards(
      [branch(1, "devon/a", { status: { load: "failed" } })],
      { search: "?done=1" },
    );
    act(() =>
      store
        .getState()
        .refreshed(1, [
          {
            branch_id: "1:devon/a",
            fetched_at: null,
            error: "RuntimeError: gh missing",
          },
        ]),
    );

    expect(pill("pr")).toHaveTextContent(
      "not read yet (RuntimeError: gh missing)",
    );
  });

  test("a PR that is merged is looked up rarely, so it is not overdue for minutes", () => {
    const merged = pr({
      pr: "merged",
      pr_number: 3,
      merge: "none",
      next: { label: "Done", who: "none", kind: "done" },
    });

    act(() => fresh(5 * 60_000, merged));

    expect(pill("pr")).not.toHaveClass("stale");
  });

  test("before its first lookup the PR box says so", () => {
    act(() => fresh(null));

    expect(pill("pr")).toHaveTextContent("not read yet");
  });
});

describe("a card whose branch conflicts with other open tasks", () => {
  const sibling = (
    name: string,
    over: Partial<SiblingConflict> = {},
  ): SiblingConflict => ({
    branch_id: `1:${name}`,
    name,
    state: "conflict",
    files: ["src/a.py", "src/b.py"],
    more: 0,
    ...over,
  });
  const info = (
    conflicts: SiblingConflict[],
    over: Partial<SiblingConflictsInfo> = {},
  ): SiblingConflictsInfo => ({
    head_known: true,
    prominent: true,
    conflicts,
    ...over,
  });
  const show = (
    siblings: SiblingConflictsInfo,
    worst: "conflict" | "inherited" | "unknown" = "conflict",
  ) =>
    showCards([
      branch(1, "devon/a", {
        status: withLaneStates(
          pr({ pr_number: 8 }),
          laneState("siblings", `siblings_${worst}`),
        ),
        sibling_conflicts: siblings,
      }),
    ]);

  test("keeps the card summary compact and opens conflict details on click", () => {
    show(info([sibling("devon/b", { files: ["a", "b", "c", "d"], more: 2 })]));

    const summary = screen.getByRole("button", {
      name: "Show conflict details: 1 merge risk",
    });
    expect(summary).toHaveTextContent("1 merge risk");
    // The popup is the Other tasks lane's: its pill is the worst of them.
    expect(slotsOf("devon/a").siblings[2]).toBe("Conflicts 1 merge risk");
    expect(
      screen.queryByRole("dialog", { name: "Conflict details" }),
    ).toBeNull();

    fireEvent.click(summary);

    const details = screen.getByRole("dialog", { name: "Conflict details" });
    expect(
      within(details).getByRole("button", { name: "Close" }),
    ).toHaveFocus();
    expect(within(details).getByText("devon/b")).toBeInTheDocument();
    expect(
      within(details).getByText("Conflicts directly with this branch."),
    ).toBeInTheDocument();
    expect(within(details).getByText("d")).toBeInTheDocument();
    expect(within(details).getByText("and 2 more files")).toBeInTheDocument();

    fireEvent.keyDown(document, { key: "Escape" });
    expect(
      screen.queryByRole("dialog", { name: "Conflict details" }),
    ).toBeNull();
    expect(summary).toHaveFocus();
  });

  test("more than three tasks collapse into a count", () => {
    show(info(["b", "c", "d", "e"].map((name) => sibling(`devon/${name}`))));

    expect(
      screen.getByRole("button", {
        name: "Show conflict details: 4 merge risks",
      }),
    ).toBeInTheDocument();
  });

  test("a head that is not fetched is unknown, never clean", () => {
    show(info([], { head_known: false }), "unknown");

    const summary = screen.getByRole("button", {
      name: "Show conflict details: Conflict check unavailable",
    });
    fireEvent.click(summary);
    expect(screen.getByText(/could not be checked/)).toBeInTheDocument();
  });

  test("another task whose head is not fetched is unknown too", () => {
    show(
      info([sibling("devon/b", { state: "unknown", files: [] })]),
      "unknown",
    );

    fireEvent.click(
      screen.getByRole("button", {
        name: "Show conflict details: 1 merge risk",
      }),
    );
    expect(
      screen.getByText(
        "Could not check this task because its head commit is not available.",
      ),
    ).toBeInTheDocument();
  });

  test("an inherited conflict says it comes through the parents", () => {
    show(info([sibling("devon/b", { state: "inherited" })]), "inherited");

    fireEvent.click(
      screen.getByRole("button", {
        name: "Show conflict details: 1 merge risk",
      }),
    );
    expect(
      screen.getByText("Conflict inherited through its parent branches."),
    ).toBeInTheDocument();
  });

  test("a task that merges cleanly shows nothing", () => {
    showCards([
      branch(1, "devon/a", {
        status: pr({ pr_number: 8 }),
        sibling_conflicts: null,
      }),
    ]);

    expect(screen.queryByText(/conflicts with/)).toBeNull();
  });
});

describe("a card's change-parent control", () => {
  const info = (over: Partial<SetParentInfo> = {}): SetParentInfo => ({
    parent: "devon/a",
    trunk: "main",
    setting: null,
    notice: null,
    ...over,
  });
  const extrasOf = (set_parent: SetParentInfo): BranchExtras =>
    branchExtras("1:devon/b", { set_parent });
  const publish = (
    store: ReturnType<typeof showCards>["store"],
    set_parent: SetParentInfo,
  ) =>
    act(() =>
      store
        .getState()
        .extrasChanged({
          branches: [extrasOf(set_parent)],
          agents_decided_at: null,
          spend_read_at: null,
        }),
    );
  // main <- a <- b <- c, and d, also on main.
  const stack = () => [
    branch(1, "devon/a", { parent: "main" }),
    branch(1, "devon/b", {
      parent: "devon/a",
      children: [{ id: "1:devon/c", name: "devon/c" }],
    }),
    branch(1, "devon/c", { parent: "devon/b" }),
    branch(1, "devon/d", { parent: "main" }),
  ];
  const parentSlot = () =>
    within(
      document.querySelector<HTMLElement>(
        'article[data-id="1:devon/b"] [data-slot="branch"]',
      ) as HTMLElement,
    );
  const body = () =>
    JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body));

  const openDialog = () => {
    fireEvent.click(
      parentSlot().getByRole("button", { name: "Change parent" }),
    );
    return within(screen.getByRole("dialog"));
  };

  test("a dialog offers the trunk and the other branches that can be the parent", () => {
    const { store } = showCards(stack());
    publish(store, info());

    expect(slotsOf("devon/b").branch[2]).toContain("Change parent");
    const dialog = openDialog();

    // Not the branch itself, what is stacked on it, or the parent it has.
    const options = within(dialog.getByRole("combobox")).getAllByRole("option");
    expect(options.map((option) => option.textContent)).toEqual([
      "Choose a branch…",
      "main (trunk)",
      "devon/d",
    ]);
    // Nothing is chosen for the person.
    expect(dialog.getByRole("button", { name: "Set parent" })).toBeDisabled();
    fireEvent.change(dialog.getByRole("combobox"), {
      target: { value: "devon/d" },
    });
    expect(dialog.getByRole("button", { name: "Set parent" })).toBeEnabled();
    expect(dialog.getByText(/points devon\/b's open PR at it/)).toBeVisible();
  });

  test("setting it answers at once, closes the dialog, and the card says what it does until it is done", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 202,
        json: async () => ({ setting: true }),
      })),
    );
    const { store } = showCards(stack());
    publish(store, info());
    const dialog = openDialog();
    fireEvent.change(dialog.getByRole("combobox"), {
      target: { value: "devon/d" },
    });

    fireEvent.click(dialog.getByRole("button", { name: "Set parent" }));

    expect(dialog.getByRole("button", { name: "Sending…" })).toBeDisabled();
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/set-parent");
    expect(body()).toEqual({ id: "1:devon/b", parent: "devon/d" });
    // Accepted: the dialog is gone and the card reads in progress, whatever the request said.
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(
      parentSlot().getByRole("button", { name: "Setting parent…" }),
    ).toBeDisabled();
    publish(store, info({ setting: "devon/d" }));
    expect(
      parentSlot().getByRole("button", { name: "Setting parent…" }),
    ).toBeDisabled();
    // Done: the new parent, and the control is back.
    publish(store, info({ parent: "devon/d" }));
    expect(
      parentSlot().getByRole("button", { name: "Change parent" }),
    ).toBeEnabled();
    vi.unstubAllGlobals();
  });

  test("finished branches are not offered as a parent", () => {
    const { store } = showCards(stack());
    publish(store, info());
    act(() =>
      store
        .getState()
        .statusChanged(
          "1:devon/d",
          pr({
            pr: "merged",
            next: { label: "Done", who: "none", kind: "done" },
          }),
          1,
        ),
    );

    const options = within(openDialog().getByRole("combobox")).getAllByRole(
      "option",
    );

    expect(options.map((option) => option.textContent)).toEqual([
      "Choose a branch…",
      "main (trunk)",
    ]);
  });

  test("a card opened in the middle of a change reads it in progress", () => {
    const { store } = showCards(stack());

    publish(store, info({ setting: "main" }));

    expect(
      parentSlot().getByRole("button", { name: "Setting parent…" }),
    ).toBeDisabled();
    expect(
      parentSlot().queryByRole("button", { name: "Change parent" }),
    ).toBeNull();
  });

  test("why a change failed is shown on the card, and it can be tried again", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 202,
        json: async () => ({ setting: true }),
      })),
    );
    const { store } = showCards(stack());
    publish(store, info());
    const dialog = openDialog();
    fireEvent.change(dialog.getByRole("combobox"), {
      target: { value: "main" },
    });
    fireEvent.click(dialog.getByRole("button", { name: "Set parent" }));
    await waitFor(() => expect(fetch).toHaveBeenCalled());

    publish(store, info({ notice: "Branch 'main' does not exist." }));

    expect(parentSlot().getByRole("alert")).toHaveTextContent(
      "Branch 'main' does not exist.",
    );
    expect(
      parentSlot().getByRole("button", { name: "Change parent" }),
    ).toBeEnabled();
    vi.unstubAllGlobals();
  });

  test("a request the server refuses shows its reason in the dialog and frees the button", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 409,
        json: async () => ({
          detail: "'devon/b' is not checked out in any worktree",
        }),
      })),
    );
    const { store } = showCards(stack());
    publish(store, info());
    const dialog = openDialog();
    fireEvent.change(dialog.getByRole("combobox"), {
      target: { value: "main" },
    });

    fireEvent.click(dialog.getByRole("button", { name: "Set parent" }));

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "not checked out in any worktree",
    );
    expect(dialog.getByRole("button", { name: "Set parent" })).toBeEnabled();
    expect(
      parentSlot().getByRole("button", { name: "Change parent" }),
    ).toBeEnabled();
    vi.unstubAllGlobals();
  });

  test("without the extras there is no control", () => {
    showCards(stack());

    expect(slotsOf("devon/b").branch[2]).not.toContain("Change parent");
  });
});

describe("a card's remove-branch control", () => {
  const info = (over: Partial<RemoveInfo> = {}): RemoveInfo => ({
    parent: "main",
    children: ["devon/c"],
    removing: false,
    notice: null,
    ...over,
  });
  const extrasOf = (remove: RemoveInfo): BranchExtras =>
    branchExtras("1:devon/b", { remove });
  const publish = (
    store: ReturnType<typeof showCards>["store"],
    remove: RemoveInfo,
  ) =>
    act(() =>
      store
        .getState()
        .extrasChanged({
          branches: [extrasOf(remove)],
          agents_decided_at: null,
          spend_read_at: null,
        }),
    );
  const stack = () => [
    branch(1, "devon/b", {
      parent: "main",
      children: [{ id: "1:devon/c", name: "devon/c" }],
    }),
    branch(1, "devon/c", { parent: "devon/b" }),
  ];
  const slot = () =>
    within(
      document.querySelector<HTMLElement>(
        'article[data-id="1:devon/b"] [data-slot="branch"]',
      ) as HTMLElement,
    );
  const body = () =>
    JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body));
  const openDialog = () => {
    fireEvent.click(slot().getByRole("button", { name: "Remove branch" }));
    return within(screen.getByRole("dialog"));
  };
  const accepted = () =>
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 202,
        json: async () => ({ removing: true }),
      })),
    );

  test("the dialog says what happens to the branch, its children and its PR before anything runs", () => {
    const { store } = showCards(stack());
    publish(store, info());

    const dialog = openDialog();

    expect(
      dialog.getByText(/Deletes the branch devon\/b and its worktree/),
    ).toBeVisible();
    expect(dialog.getByText(/Moves devon\/c onto/)).toHaveTextContent(
      "Moves devon/c onto main and syncs them.",
    );
    expect(dialog.getByText(/Closes its open PR/)).toBeVisible();
    expect(dialog.getByRole("checkbox")).not.toBeChecked();
  });

  test("children with no parent to move to are said to be refused", () => {
    const { store } = showCards(stack());
    publish(store, info({ parent: null }));

    expect(
      openDialog().getByText(/no recorded parent to move them to/),
    ).toBeVisible();
  });

  test("removing answers at once, sends the reason and force, and the card reads in progress until it is gone", async () => {
    accepted();
    const { store } = showCards(stack());
    publish(store, info());
    const dialog = openDialog();
    fireEvent.change(dialog.getByRole("textbox"), {
      target: { value: "superseded" },
    });
    fireEvent.click(dialog.getByRole("checkbox"));

    fireEvent.click(dialog.getByRole("button", { name: "Remove branch" }));

    expect(dialog.getByRole("button", { name: "Sending…" })).toBeDisabled();
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/remove-branch");
    expect(body()).toEqual({
      id: "1:devon/b",
      force: true,
      reason: "superseded",
    });
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    expect(slot().getByRole("button", { name: "Removing…" })).toBeDisabled();
    publish(store, info({ removing: true }));
    expect(slot().getByRole("button", { name: "Removing…" })).toBeDisabled();
    vi.unstubAllGlobals();
  });

  test("a card opened in the middle of a removal reads it in progress", () => {
    const { store } = showCards(stack());

    publish(store, info({ removing: true }));

    expect(slot().getByRole("button", { name: "Removing…" })).toBeDisabled();
  });

  test("why a removal failed is shown on the card, and it can be tried again", async () => {
    accepted();
    const { store } = showCards(stack());
    publish(store, info());
    fireEvent.click(
      openDialog().getByRole("button", { name: "Remove branch" }),
    );
    await waitFor(() => expect(fetch).toHaveBeenCalled());

    publish(store, info({ notice: "Worktree has uncommitted changes." }));

    expect(slot().getByRole("alert")).toHaveTextContent(
      "Worktree has uncommitted changes.",
    );
    expect(slot().getByRole("button", { name: "Remove branch" })).toBeEnabled();
    vi.unstubAllGlobals();
  });

  test("a request the server refuses shows its reason in the dialog and frees the button", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 409,
        json: async () => ({ detail: "Its PR is being merged." }),
      })),
    );
    const { store } = showCards(stack());
    publish(store, info());
    const dialog = openDialog();

    fireEvent.click(dialog.getByRole("button", { name: "Remove branch" }));

    expect(await dialog.findByRole("alert")).toHaveTextContent(
      "Its PR is being merged.",
    );
    expect(dialog.getByRole("button", { name: "Remove branch" })).toBeEnabled();
    vi.unstubAllGlobals();
  });

  test("without the extras there is no control", () => {
    showCards(stack());

    expect(slot().queryByRole("button", { name: "Remove branch" })).toBeNull();
  });
});

describe("a merged PR with comments to acknowledge", () => {
  const comments = [
    {
      kind: "review" as const,
      author: "copilot-pull-request-reviewer",
      body: "Needs a closer look: the retry never gives up.",
      url: "https://github.com/o/r/pull/5#pullrequestreview-1",
    },
    {
      kind: "thread" as const,
      author: "sam",
      body: "Why a set here?",
      url: "https://github.com/o/r/pull/5#discussion_r2",
    },
  ];
  const merged = pr({
    pr: "merged",
    review: "approved",
    next: {
      label: "Acknowledge",
      who: "you",
      kind: "acknowledge",
      would_be: null,
    },
    unacknowledged_comments: comments,
  });

  test("shows its comments with their authors and links, beside an Acknowledge button", () => {
    showCards([branch(1, "devon/a", { status: merged })]);

    expect(screen.getByRole("button", { name: "Acknowledge" })).toBeEnabled();
    expect(
      screen.getByRole("link", { name: "copilot-pull-request-reviewer" }),
    ).toHaveAttribute(
      "href",
      "https://github.com/o/r/pull/5#pullrequestreview-1",
    );
    expect(
      screen.getByText("Needs a closer look: the retry never gives up."),
    ).toBeInTheDocument();
    expect(screen.getByText("Why a set here?")).toBeInTheDocument();
  });

  test("pressing Acknowledge disables the button and says what it is doing until the server answers", async () => {
    let answer: (value: { ok: boolean; status: number }) => void = () => {};
    const fetchMock = vi.fn((...args: [string, RequestInit?]) => {
      void args;
      return new Promise((resolve) => {
        answer = resolve as typeof answer;
      });
    });
    vi.stubGlobal("fetch", fetchMock);
    showCards([branch(1, "devon/a", { status: merged })]);

    await act(async () => {
      screen.getByRole("button", { name: "Acknowledge" }).click();
    });

    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe("/api/acknowledge");
    expect(JSON.parse(String(init?.body))).toEqual({
      id: "1:devon/a",
      pr_number: 5,
    });
    expect(
      screen.getByRole("button", { name: "Acknowledging…" }),
    ).toBeDisabled();
    await act(async () => answer({ ok: true, status: 204 }));
    vi.unstubAllGlobals();
  });

  test("a refusal shows its reason and frees the button", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 409,
        json: async () => ({ detail: "Its PR is not merged." }),
      })),
    );
    showCards([branch(1, "devon/a", { status: merged })]);

    await act(async () => {
      screen.getByRole("button", { name: "Acknowledge" }).click();
    });

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Its PR is not merged.",
    );
    expect(screen.getByRole("button", { name: "Acknowledge" })).toBeEnabled();
    vi.unstubAllGlobals();
  });
});

describe("the card of a removed branch's merged PR", () => {
  const comments = [
    {
      kind: "review" as const,
      author: "sam",
      body: "Back off on retry.",
      url: "https://github.com/o/r/pull/9#r1",
    },
  ];
  const status = pr({
    pr: "merged",
    pr_number: 9,
    next: {
      label: "Acknowledge",
      who: "you",
      kind: "acknowledge",
      would_be: null,
    },
    unacknowledged_comments: comments,
  });
  const removed = branch(1, "devon/gone", {
    id: "1:~pr9",
    removed: true,
    status,
  });

  test("is a normal card with the Next slot, its comments and Acknowledge, and says git and worktree facts do not apply", () => {
    showCards([removed]);

    expect(screen.getByRole("button", { name: "Acknowledge" })).toBeEnabled();
    expect(screen.getByText("Back off on retry.")).toBeInTheDocument();
    expect(
      screen.getAllByText("n/a (branch removed)").length,
    ).toBeGreaterThanOrEqual(3);
    expect(screen.queryByRole("button", { name: "Refresh" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove branch" })).toBeNull();
  });

  test("sends its PR number, since the branch is no longer tracked", async () => {
    const fetchMock = vi.fn(async (...args: [string, RequestInit?]) => {
      void args;
      return { ok: true, status: 204, json: async () => ({}) };
    });
    vi.stubGlobal("fetch", fetchMock);
    showCards([removed]);

    await act(async () => {
      screen.getByRole("button", { name: "Acknowledge" }).click();
    });

    expect(JSON.parse(String(fetchMock.mock.calls[0][1]?.body))).toEqual({
      id: "1:~pr9",
      pr_number: 9,
    });
    vi.unstubAllGlobals();
  });

  test("is among the cards that need you, next to an ordinary one, and the Next filter for done does not hide it", () => {
    showCards([removed, branch(1, "devon/live", { status: pr() })]);

    expect(screen.getByText("devon/gone")).toBeInTheDocument();
    expect(screen.getByText("devon/live")).toBeInTheDocument();
    expect(screen.queryByText(/done hidden/)).toBeNull();
  });
});

describe("parking a branch", () => {
  const parkInfo = (
    over: Partial<NonNullable<LoadedStatus["park"]>> = {},
  ): NonNullable<LoadedStatus["park"]> => ({
    until: "time",
    at: "2026-12-21T09:00:00Z",
    target: null,
    target_pr_number: null,
    note: "API change",
    since: "2026-12-14T12:00:00Z",
    ...over,
  });
  const parkSlot = () =>
    within(
      document.querySelector<HTMLElement>(
        'article[data-id="1:devon/a"] [data-slot="park"]',
      ) as HTMLElement,
    );
  const body = () =>
    JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body));

  test("a card that is not parked offers Park, and the dialog parks it until a quick pick", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => parkInfo(),
      })),
    );
    showCards([
      branch(1, "devon/a", {
        status: withLaneStates(pr(), laneState("park", "park_none")),
      }),
      branch(1, "devon/b"),
    ]);

    fireEvent.click(parkSlot().getByRole("button", { name: "Park" }));
    const dialog = within(screen.getByRole("dialog"));
    // Nothing is chosen for the person.
    expect(dialog.getByRole("button", { name: "Park" })).toBeDisabled();
    fireEvent.click(dialog.getByRole("button", { name: "Tomorrow 9am" }));
    fireEvent.change(dialog.getByPlaceholderText("Waiting on the API change"), {
      target: { value: " API change " },
    });
    fireEvent.click(dialog.getByRole("button", { name: "Park" }));

    expect(dialog.getByRole("button", { name: "Parking…" })).toBeDisabled();
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/park");
    expect(body()).toMatchObject({
      id: "1:devon/a",
      until: "time",
      target: null,
      note: "API change",
    });
    expect(new Date(body().at).getHours()).toBe(9);
    await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
    vi.unstubAllGlobals();
  });

  test("waiting for a branch to be merged offers the other branches, with their PR when they have one, and parks on it", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 200,
        json: async () => parkInfo(),
      })),
    );
    showCards([
      branch(1, "devon/a", {
        status: withLaneStates(pr(), laneState("park", "park_none")),
      }),
      branch(1, "devon/b", { status: pr({ pr_number: 7 }) }),
      branch(1, "devon/c", { status: noPr() }),
    ]);
    fireEvent.click(parkSlot().getByRole("button", { name: "Park" }));
    const dialog = within(screen.getByRole("dialog"));

    expect(
      dialog.queryByRole("radio", { name: /PR is merged|task is done/ }),
    ).toBeNull();
    fireEvent.click(
      dialog.getByRole("radio", { name: "Until a branch is merged" }),
    );

    const select = dialog.getByRole("combobox", { name: "Branch to wait for" });
    expect(
      within(select)
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual(["Choose a branch…", "devon/b (#7)", "devon/c"]);
    fireEvent.change(select, { target: { value: "1:devon/c" } });
    fireEvent.click(dialog.getByRole("button", { name: "Park" }));

    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(body()).toMatchObject({
      id: "1:devon/a",
      until: "task_done",
      target: "1:devon/c",
      at: null,
    });
    vi.unstubAllGlobals();
  });

  test("a parked card says until when and why, offers Unpark, and flags what needs you anyway", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 204,
        json: async () => undefined,
      })),
    );
    const status = withLaneStates(
      pr({
        ci: "failed",
        park: parkInfo(),
        blockers: ["parked"],
        next: {
          label: "Parked",
          who: "parked",
          kind: "parked",
          would_be: { label: "Fix / re-run CI", who: "you", kind: "fix_ci" },
        },
      }),
      laneState("park", "park_parked"),
    );
    showCards([branch(1, "devon/a", { status })]);

    const slot = parkSlot();
    expect(slot.getByText(/^Parked until /)).toBeVisible();
    expect(slot.getByText("API change")).toBeVisible();
    expect(slot.getByText("Needs you: Fix / re-run CI")).toBeVisible();
    fireEvent.click(slot.getByRole("button", { name: "Unpark" }));

    expect(slot.getByRole("button", { name: "Unparking…" })).toBeDisabled();
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/unpark");
    expect(body()).toEqual({ id: "1:devon/a" });
    vi.unstubAllGlobals();
  });
});

describe("a card's commits-behind-base control", () => {
  const info = (over: Partial<BehindBaseInfo> = {}): BehindBaseInfo => ({
    base: "main",
    behind: 3,
    syncing: false,
    notice: null,
    ...over,
  });
  const publish = (
    store: ReturnType<typeof showCards>["store"],
    behind_base: BehindBaseInfo,
  ) =>
    act(() =>
      store.getState().extrasChanged({
        branches: [branchExtras("1:devon/b", { behind_base })],
        agents_decided_at: null,
        spend_read_at: null,
      }),
    );
  const slot = () =>
    within(
      document.querySelector<HTMLElement>(
        'article[data-id="1:devon/b"] [data-slot="branch"]',
      ) as HTMLElement,
    );
  const label = "commits behind main: 3";

  test("it says how many commits the branch is behind and what clicking does", () => {
    const { store } = showCards([branch(1, "devon/b", { parent: "main" })]);

    publish(store, info());

    expect(slot().getByRole("button", { name: label })).toHaveAttribute(
      "title",
      "Merge main into this stack and push",
    );
  });

  test("it names the repo's base branch", () => {
    const { store } = showCards([branch(1, "devon/b", { parent: "master" })]);

    publish(store, info({ base: "master", behind: 12 }));

    expect(
      slot().getByRole("button", { name: "commits behind master: 12" }),
    ).toHaveAttribute("title", "Merge master into this stack and push");
  });

  test("nothing shows when the branch is not behind", () => {
    const { store } = showCards([branch(1, "devon/b", { parent: "main" })]);

    publish(store, info({ behind: 0 }));

    expect(slot().queryByRole("button", { name: /commits behind/ })).toBeNull();
  });

  test("clicking starts the sync at once, reads in progress, and is freed when it ends", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: true,
        status: 202,
        json: async () => ({ syncing: true }),
      })),
    );
    const { store } = showCards([branch(1, "devon/b", { parent: "main" })]);
    publish(store, info());

    fireEvent.click(slot().getByRole("button", { name: label }));

    expect(slot().getByRole("button", { name: "Syncing…" })).toBeDisabled();
    await waitFor(() => expect(fetch).toHaveBeenCalled());
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/api/sync-base");
    expect(JSON.parse(String(vi.mocked(fetch).mock.calls[0][1]?.body))).toEqual(
      { id: "1:devon/b" },
    );
    publish(store, info({ syncing: true }));
    expect(slot().getByRole("button", { name: "Syncing…" })).toBeDisabled();
    publish(store, info({ behind: 0 }));
    expect(
      slot().queryByRole("button", { name: /Syncing|commits behind/ }),
    ).toBeNull();
    vi.unstubAllGlobals();
  });

  test("a card opened in the middle of a sync reads it in progress", () => {
    const { store } = showCards([branch(1, "devon/b", { parent: "main" })]);

    publish(store, info({ syncing: true }));

    expect(slot().getByRole("button", { name: "Syncing…" })).toBeDisabled();
  });

  test("why a sync failed is shown on the card, and it can be tried again", () => {
    const { store } = showCards([branch(1, "devon/b", { parent: "main" })]);

    publish(store, info({ notice: "Merge conflict while syncing." }));

    expect(slot().getByRole("alert")).toHaveTextContent(
      "Merge conflict while syncing.",
    );
    expect(slot().getByRole("button", { name: label })).toBeEnabled();
  });

  test("a request the server refuses shows its reason and frees the button", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => ({
        ok: false,
        status: 409,
        json: async () => ({ detail: "It is already syncing." }),
      })),
    );
    const { store } = showCards([branch(1, "devon/b", { parent: "main" })]);
    publish(store, info());

    fireEvent.click(slot().getByRole("button", { name: label }));

    expect(await slot().findByRole("alert")).toHaveTextContent(
      "It is already syncing.",
    );
    expect(slot().getByRole("button", { name: label })).toBeEnabled();
    vi.unstubAllGlobals();
  });
});
