import { act, fireEvent, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import type { Branch, LiveStatus } from "../api/generated";
import { branch, noPr, pr, repo, snapshot, NOW } from "../testing/fixtures";
import { renderWith } from "../testing/render";
import { App } from "./App";

const needsMe = pr({ pr_number: 1 }); // "Request review", who: you
const waiting = pr({
  pr_number: 2,
  review: "requested",
  next: { label: "Waiting for review", who: "others", kind: "wait_review" },
});
const running = pr({
  pr_number: 3,
  ci: "running",
  next: { label: "Waiting on CI", who: "ci", kind: "wait_ci" },
});
const merged = pr({
  pr: "merged",
  pr_number: 4,
  merge: "none",
  review: "approved",
  next: { label: "Done", who: "none", kind: "done" },
});

function show(branches: Branch[], search = "", options: Parameters<typeof renderWith>[2] = {}) {
  return renderWith(<App clock={() => NOW} />, snapshot(branches), { search, ...options });
}

const sectionKeys = () =>
  [...document.querySelectorAll<HTMLElement>(".cards-section")].map((el) => el.dataset.key);

const namesIn = (key: string): string[] => {
  const section = [...document.querySelectorAll<HTMLElement>(".cards-section")].find((el) => el.dataset.key === key);
  return [...(section?.querySelectorAll('.card [data-slot="branch"] .branch, .card-stub > .branch') ?? [])].map(
    (el) => el.textContent ?? "",
  );
};

describe("the stacked view as the default", () => {
  const branches = () => [
    branch(1, "devon/a", { status: waiting }),
    branch(1, "devon/b", { status: needsMe }),
    branch(1, "devon/c", { status: running }),
    branch(1, "devon/d", { status: needsMe }),
  ];

  // Like branches(), as a stack: a is the root, the others are stacked on it.
  const stackOf = () => [
    branch(1, "devon/a", { status: waiting }),
    branch(1, "devon/b", { parent: "devon/a", status: needsMe }),
    branch(1, "devon/c", { parent: "devon/a", status: running }),
    branch(1, "devon/d", { parent: "devon/a", status: needsMe }),
  ];

  test("is the default, one section per repo with every branch a card", () => {
    show(branches());

    expect(sectionKeys()).toEqual(["repo:1"]);
    expect(namesIn("repo:1")).toEqual(["devon/a", "devon/b", "devon/c", "devon/d"]);
    expect(screen.getByRole("button", { name: "Branches" })).toHaveAttribute("aria-pressed", "true");
    expect(document.querySelectorAll(".card-stub")).toHaveLength(0);
  });

  test("sections collapse, and the choice is remembered", () => {
    const { preferences } = show(branches());

    fireEvent.click(document.querySelector(".cards-group button") as HTMLElement);

    expect(namesIn("repo:1")).toEqual([]);
    expect(preferences.saved.collapsed).toEqual(["repo:1"]);
    fireEvent.click(document.querySelector(".cards-group button") as HTMLElement);
    expect(namesIn("repo:1")).toHaveLength(4);
  });

  test("a remembered collapsed section starts collapsed", () => {
    show(branches(), "", { collapsed: ["repo:1"] });

    expect(namesIn("repo:1")).toEqual([]);
  });

  test("shows a slim stub for a finished parent above its children", () => {
    show([
      branch(1, "devon/a", { status: merged }),
      branch(1, "devon/b", { parent: "devon/a", status: needsMe }),
    ]);

    expect(namesIn("repo:1")).toEqual(["devon/a", "devon/b"]);
    const stub = document.querySelector(".card-stub") as HTMLElement;
    expect(stub).toHaveTextContent("devon/a");
    expect(stub).toHaveTextContent("#4 merged");
    // The stub is not a card and not counted.
    expect(document.querySelectorAll("article.card")).toHaveLength(1);
  });

  test("a branch the Blockers filter leaves out is a slim stub in place", () => {
    show(stackOf(), "?blockers=me");

    expect(namesIn("repo:1")).toEqual(["devon/a", "devon/b", "devon/c", "devon/d"]);
    expect([...document.querySelectorAll(".card-stub .branch")].map((el) => el.textContent)).toEqual([
      "devon/a",
      "devon/c",
    ]);
    expect(document.querySelectorAll("article.card")).toHaveLength(2);
  });

  test("a stack with nothing to show under the filter is left out, with its repo", () => {
    show([branch(1, "devon/a", { status: waiting }), branch(1, "devon/b", { parent: "devon/a", status: running })], "?blockers=me");

    expect(sectionKeys()).toEqual([]);
    expect(screen.getByText("No branches match the current filters.")).toBeInTheDocument();
  });

  test("a branch blocked on several things is one card, found by each of its blockers", () => {
    const both = pr({
      pr_number: 6,
      ci: "failed",
      review: "requested",
      next: { label: "Fix / re-run CI", who: "you", kind: "fix_ci", would_be: null },
      blockers: ["me", "teammates"],
    });
    show(
      [branch(1, "devon/a", { status: needsMe }), branch(1, "devon/b", { parent: "devon/a", status: both })],
      "?blockers=teammates",
    );

    expect(document.querySelectorAll("article.card")).toHaveLength(1);
    expect(document.querySelector("article.card")).toHaveAttribute("data-id", "1:devon/b");
    expect(document.querySelectorAll(".card-stub")).toHaveLength(1);
  });

  test("a card whose next action changed leaves a filtered view and becomes a stub", () => {
    const { store } = show(stackOf(), "?blockers=me");
    expect(document.querySelector('article[data-id="1:devon/b"]')).not.toBeNull();

    act(() => {
      store.getState().statusChanged("1:devon/b", running, 1);
    });

    expect(document.querySelector('article[data-id="1:devon/b"]')).toBeNull();
    expect(document.querySelector('.card-stub[data-id="1:devon/b"]')).not.toBeNull();
  });
});

describe("the stacked view", () => {
  const stack = () => [
    branch(1, "devon/a", { status: needsMe, children: [{ id: "1:devon/b", name: "devon/b" }, { id: "1:devon/c", name: "devon/c" }], stack_pos: 1, stack_height: 2 }),
    branch(1, "devon/b", { parent: "devon/a", status: waiting }),
    branch(1, "devon/c", { parent: "devon/a", status: running }),
  ];

  test("groups by repo, indents by depth and draws rails to the parents", () => {
    show(stack());

    expect(sectionKeys()).toEqual(["repo:1"]);
    expect(document.querySelector(".cards")).toHaveClass("cards-stacked");
    const b = document.querySelector<HTMLElement>('article[data-id="1:devon/b"]') as HTMLElement;
    const c = document.querySelector<HTMLElement>('article[data-id="1:devon/c"]') as HTMLElement;
    expect(b.style.getPropertyValue("--depth")).toBe("1");
    expect(b.querySelector(".rail-seg")).toHaveAttribute("data-kind", "tee");
    expect(c.querySelector(".rail-seg")).toHaveAttribute("data-kind", "corner");
    expect(document.querySelector('article[data-id="1:devon/a"] .card-rail')).toBeNull();
    expect(screen.getByRole("button", { name: "Branches" })).toHaveAttribute("aria-pressed", "true");
  });

  test("shows separate ancestor and descendant counts", () => {
    show(stack());

    const a = document.querySelector('article[data-id="1:devon/a"]') as HTMLElement;
    expect(a.querySelector('[data-slot="ancestors"]')).toHaveTextContent("0");
    expect(a.querySelector('[data-slot="descendants"]')).toHaveTextContent("2");
    const b = document.querySelector('article[data-id="1:devon/b"]') as HTMLElement;
    expect(b.querySelector('[data-slot="ancestors"]')).toHaveTextContent("1");
    expect(b.querySelector('[data-slot="descendants"]')).toHaveTextContent("0");
  });

  test("keeps a finished parent as a stub", () => {
    show(
      [
        branch(1, "devon/a", { status: merged }),
        branch(1, "devon/b", { parent: "devon/a", status: needsMe, depth: 1 }),
      ],
      "",
    );

    expect(namesIn("repo:1")).toEqual(["devon/a", "devon/b"]);
    expect(document.querySelector(".card-stub")).toBeTruthy();
  });
});

test("no branches match the filters is said, not left blank", () => {
  const statuses: LiveStatus[] = [needsMe, noPr()];
  show(statuses.map((status, i) => branch(1, `devon/${i}`, { status })), "?q=zzz");

  expect(screen.getByText("No branches match the current filters.")).toBeInTheDocument();
});

test("repos are sections in the stacked view, named", () => {
  renderWith(
    <App clock={() => NOW} />,
    snapshot([branch(1, "devon/a", { status: needsMe }), branch(2, "devon/x", { status: needsMe })], [
      repo(1, "alpha"),
      repo(2, "beta"),
    ]),
    { search: "" },
  );

  expect(screen.getByRole("button", { name: /alpha/ })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: /beta/ })).toBeInTheDocument();
});
