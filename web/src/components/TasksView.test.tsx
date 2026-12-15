import { act, fireEvent, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { WorkItem } from "../api/generated";
import { NOW, snapshot, branch } from "../testing/fixtures";
import { renderWith } from "../testing/render";
import { workItem } from "../testing/workFixtures";
import { App } from "./App";

function show(items: WorkItem[] | null, search = "?view=tasks") {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({ items: items ?? [] }), { status: 200 })),
  );
  const rendered = renderWith(<App clock={() => NOW} />, snapshot([branch(1, "devon/a")]), { search });
  if (items) act(() => rendered.store.getState().workChanged(items));
  return rendered;
}

const cardIds = () => [...document.querySelectorAll<HTMLElement>("#tasks article.card")].map((c) => c.dataset.id);
const card = (id: string) => document.querySelector<HTMLElement>(`#tasks article[data-id="${id}"]`) as HTMLElement;

afterEach(() => vi.unstubAllGlobals());

const items = [
  workItem("w-1", { title: "The epic", priority: 1, description: "Ship it." }),
  workItem("w-2", { title: "Child", parent_id: "w-1", priority: 2, blocked: true, ready: false, depends_on: [{ id: "w-3", kind: "blocks" }] }),
  workItem("w-3", {
    title: "Blocker",
    parent_id: "w-1",
    priority: 0,
    blocks: [{ id: "w-2", kind: "blocks" }],
    claims: [{ holder: "agent-7", kind: "agent", state: "working", link: null }],
    comment_count: 2,
  }),
  workItem("w-4", { title: "Done thing", status: "closed", ready: false, close_reason: "shipped" }),
];

describe("the Tasks tab", () => {
  test("is a tab, and lists open items by parent with the indentation of the Branches view", () => {
    show(items);

    expect(screen.getByRole("button", { name: "Tasks" })).toHaveAttribute("aria-pressed", "true");
    expect(cardIds()).toEqual(["w-1", "w-3", "w-2"]);
    expect(card("w-3").style.getPropertyValue("--depth")).toBe("1");
    expect(card("w-3").querySelector(".card-rail")).not.toBeNull();
    expect(screen.getByText("3 of 4 tasks")).toBeInTheDocument();
  });

  test("a card shows the priority, state, comments and ages", () => {
    show(items);

    const blocker = card("w-3");
    expect(within(blocker).getByText("P0")).toHaveClass("tone-red");
    expect(within(blocker).getByText("In progress by agent-7")).toHaveClass("tone-purple");
    expect(within(blocker).getByText("2 comments")).toBeInTheDocument();
    expect(within(blocker).getByText("created 1d ago")).toBeInTheDocument();
    expect(within(blocker).getByText("updated 1h ago")).toBeInTheDocument();
    expect(within(card("w-2")).getByText("Blocked by w-3")).toHaveClass("tone-orange");
    expect(within(card("w-1")).getByText("Ready")).toHaveClass("tone-green");
    expect(within(card("w-1")).getByText("P1")).toHaveClass("tone-amber");
  });

  test("the priority, status and state pills each say what they are", () => {
    show(items);

    const ready = card("w-1");
    expect(within(ready).getByText("Priority")).toBeInTheDocument();
    expect(within(ready).getByText("Status")).toBeInTheDocument();
    expect(within(ready).getByText("State")).toBeInTheDocument();
  });

  test("dependency chips go both ways and scroll to the other card", () => {
    show(items);
    const scroll = vi.fn();
    Element.prototype.scrollIntoView = scroll;

    fireEvent.click(within(card("w-2")).getByRole("button", { name: "w-3" }));

    expect(scroll).toHaveBeenCalled();
    expect(card("w-3")).toHaveFocus();
    expect(within(card("w-3")).getByRole("button", { name: "w-2" })).toBeInTheDocument();
  });

  test("a closed item shows under Status: Closed, with its reason", () => {
    show(items, "?view=tasks&status=closed");

    expect(cardIds()).toEqual(["w-4"]);
    expect(within(card("w-4")).getByText("Closed: shipped")).toHaveClass("tone-gray");
  });

  test("a closed parent is a slim stub above its open children", () => {
    show([workItem("w-1", { status: "closed", ready: false }), workItem("w-2", { parent_id: "w-1" })]);

    expect(document.querySelector('#tasks .card-stub[data-id="w-1"]')).not.toBeNull();
    expect(cardIds()).toEqual(["w-2"]);
  });

  test("the filters write the URL and narrow the list", () => {
    const { url } = show(items);

    fireEvent.change(screen.getByLabelText("Priority"), { target: { value: "0" } });
    expect(url.location.search).toBe("?view=tasks&priority=0");
    expect(cardIds()).toEqual(["w-3"]);
    // Its parent stays as a stub.
    expect(document.querySelector('#tasks .card-stub[data-id="w-1"]')).not.toBeNull();

    fireEvent.change(screen.getByLabelText("Priority"), { target: { value: "" } });
    fireEvent.change(screen.getByLabelText("State"), { target: { value: "blocked" } });
    expect(cardIds()).toEqual(["w-2"]);
    fireEvent.change(screen.getByRole("searchbox"), { target: { value: "nothing like it" } });
    expect(screen.getByText("No tasks match the current filters.")).toBeInTheDocument();
  });

  test("a long description starts collapsed", () => {
    show([workItem("w-1", { description: "x".repeat(400) })]);

    const toggle = within(card("w-1")).getByRole("button", { name: "Show more" });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(within(card("w-1")).getByRole("button", { name: "Show less" })).toBeInTheDocument();
  });

  test("with no items it says how to create one", () => {
    show([]);

    expect(screen.getByText(/No tasks yet/)).toHaveTextContent('tt work create "title" -p 1');
    expect(screen.queryByText(/read-only/)).toBeNull();
  });

  test("fetches the items when none were pushed, and a pushed list replaces them", async () => {
    const { store } = show(null);

    expect(await screen.findByText(/No tasks yet/)).toBeInTheDocument();
    act(() => store.getState().workChanged([workItem("w-1")], 99));
    expect(cardIds()).toEqual(["w-1"]);
  });
});
