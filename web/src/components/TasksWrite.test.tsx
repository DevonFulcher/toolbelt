import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import type { WorkItem } from "../api/generated";
import { NOW, snapshot, branch } from "../testing/fixtures";
import { renderWith } from "../testing/render";
import { workItem } from "../testing/workFixtures";
import { App } from "./App";

interface Call {
  method: string;
  url: string;
  body: unknown;
}
let calls: Call[];
let refuse: Record<string, { status: number; detail: unknown }>;

beforeEach(() => {
  calls = [];
  refuse = {};
  Element.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      if (method === "GET") {
        if (url === "/api/work/w-1") {
          return new Response(
            JSON.stringify({ ...workItem("w-1"), comments: [{ id: 1, item_id: "w-1", author: "agent-7", body: "On it.", created_at: "2026-10-20T10:00:00Z" }] }),
          );
        }
        return new Response(JSON.stringify({ items: base }));
      }
      calls.push({ method, url, body: init?.body ? JSON.parse(String(init.body)) : undefined });
      const refused = refuse[`${method} ${url}`];
      if (refused) return new Response(JSON.stringify({ detail: refused.detail }), { status: refused.status });
      return new Response(JSON.stringify({ id: "w-1" }), { status: 202 });
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

const base = [
  workItem("w-1", { title: "First", description: "Ship it." }),
  workItem("w-2", { title: "Second", priority: 1 }),
];

function show(items: WorkItem[] = base) {
  const rendered = renderWith(<App clock={() => NOW} />, snapshot([branch(1, "devon/a")]), { search: "?view=tasks" });
  act(() => rendered.store.getState().workChanged(items));
  return rendered;
}
const card = (id: string) => document.querySelector<HTMLElement>(`#tasks article[data-id="${id}"]`) as HTMLElement;
const ids = () => [...document.querySelectorAll<HTMLElement>("#tasks article.card")].map((c) => c.dataset.id);

describe("creating a task", () => {
  test("the form needs a title, then posts, reads Creating… and closes with the card focused when the event arrives", async () => {
    const { store } = show();
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    const form = screen.getByRole("form", { name: "New task" });

    fireEvent.submit(form);
    expect(within(form).getByRole("alert")).toHaveTextContent("A task needs a title.");
    expect(calls).toEqual([]);

    fireEvent.change(within(form).getByLabelText("Title"), { target: { value: "Brand new" } });
    fireEvent.change(within(form).getByLabelText("Priority"), { target: { value: "0" } });
    fireEvent.change(within(form).getByLabelText("Depends on"), { target: { value: "w-2" } });
    fireEvent.submit(form);

    expect(within(form).getByRole("button", { name: "Creating…" })).toBeDisabled();
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({ method: "POST", url: "/api/work", body: { title: "Brand new", priority: 0, depends_on: ["w-2"], parent_id: null } });
    // Accepted, but the form stays until the server's list shows the task.
    expect(screen.getByRole("form", { name: "New task" })).toBeInTheDocument();

    act(() => store.getState().workChanged([...base, workItem("w-3", { title: "Brand new", priority: 0 })]));
    await waitFor(() => expect(screen.queryByRole("form", { name: "New task" })).toBeNull());
    expect(card("w-3")).toHaveFocus();
    expect(store.getState().workOps).toEqual({});
  });

  test("a refusal shows the server's reason on the form, which stays open", async () => {
    refuse["POST /api/work"] = { status: 422, detail: [{ msg: "unknown parent" }] };
    show();
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    const form = screen.getByRole("form", { name: "New task" });
    fireEvent.change(within(form).getByLabelText("Title"), { target: { value: "x" } });
    fireEvent.submit(form);

    expect(await within(form).findByText("unknown parent")).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Create task" })).toBeEnabled();
    fireEvent.click(within(form).getByRole("button", { name: "Dismiss" }));
    expect(within(form).queryByText("unknown parent")).toBeNull();
  });

  test("Escape cancels the form", () => {
    show();
    fireEvent.click(screen.getByRole("button", { name: "New task" }));
    fireEvent.keyDown(screen.getByLabelText("Title"), { key: "Escape" });
    expect(screen.queryByRole("form", { name: "New task" })).toBeNull();
  });
});

describe("editing a task", () => {
  test("sends only what changed and reads Saving… until the event", async () => {
    const { store } = show();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Edit" }));
    const form = screen.getByRole("form", { name: "Edit w-1" });
    fireEvent.change(within(form).getByLabelText("Title"), { target: { value: "Renamed" } });
    fireEvent.change(within(form).getByLabelText("Depends on"), { target: { value: "w-2" } });
    fireEvent.submit(form);

    expect(within(form).getByRole("button", { name: "Saving…" })).toBeDisabled();
    expect(within(card("w-2")).getByRole("button", { name: "Edit" })).toBeEnabled();
    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[0]).toMatchObject({ method: "PATCH", url: "/api/work/w-1", body: { title: "Renamed" } });
    expect(calls[1]).toMatchObject({ method: "PUT", url: "/api/work/w-1/dependencies", body: { depends_on: ["w-2"] } });

    act(() =>
      store.getState().workChanged([
        workItem("w-1", { title: "Renamed", updated_at: "2026-10-21T00:00:00Z", depends_on: [{ id: "w-2", kind: "blocks" }] }),
        base[1],
      ]),
    );
    await waitFor(() => expect(screen.queryByRole("form", { name: "Edit w-1" })).toBeNull());
    expect(within(card("w-1")).getByText("Renamed")).toBeInTheDocument();
  });

  test("with nothing changed it just closes, and a failure event shows on that card", async () => {
    const { store } = show();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Edit" }));
    fireEvent.submit(screen.getByRole("form", { name: "Edit w-1" }));
    expect(calls).toEqual([]);
    expect(screen.queryByRole("form", { name: "Edit w-1" })).toBeNull();

    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Edit" }));
    const form = screen.getByRole("form", { name: "Edit w-1" });
    fireEvent.change(within(form).getByLabelText("Parent"), { target: { value: "w-2" } });
    fireEvent.submit(form);
    await waitFor(() => expect(calls).toHaveLength(1));
    act(() => store.getState().workFailed("w-1", "parent loop"));

    expect(within(form).getByRole("alert")).toHaveTextContent("parent loop");
    expect(within(form).getByRole("button", { name: "Save" })).toBeEnabled();
    expect(within(card("w-2")).queryByText("parent loop")).toBeNull();
  });

  test("Escape cancels the editor", () => {
    show();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Edit" }));
    fireEvent.keyDown(screen.getByLabelText("Title"), { key: "Escape" });
    expect(screen.queryByRole("form", { name: "Edit w-1" })).toBeNull();
  });
});

describe("closing, reopening and deleting", () => {
  test("close asks for a reason, then reads Closing…", async () => {
    const { store } = show();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Close" }));
    const form = screen.getByRole("form", { name: "Close w-1" });
    fireEvent.change(within(form).getByLabelText("Reason (optional)"), { target: { value: "shipped" } });
    fireEvent.submit(form);

    expect(within(form).getByRole("button", { name: "Closing…" })).toBeDisabled();
    await waitFor(() => expect(calls).toHaveLength(1));
    expect(calls[0]).toMatchObject({ method: "PATCH", body: { status: "closed", close_reason: "shipped" } });
    act(() => store.getState().workChanged([workItem("w-1", { status: "closed", close_reason: "shipped", ready: false }), base[1]]));
    expect(screen.queryByRole("form", { name: "Close w-1" })).toBeNull();
  });

  test("reopen is one click", async () => {
    show([workItem("w-1", { status: "closed", ready: false })]);
    fireEvent.change(screen.getByLabelText("Status"), { target: { value: "closed" } });
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Reopen" }));

    expect(within(card("w-1")).getByRole("button", { name: "Reopening…" })).toBeDisabled();
    await waitFor(() => expect(calls[0]).toMatchObject({ method: "PATCH", body: { status: "open" } }));
  });

  test("delete says what happens and can be cancelled; confirming reads Deleting… until the card goes", async () => {
    const { store } = show();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Delete" }));
    expect(within(card("w-1")).getByText(/dependency links and comments are removed.*children become top-level.*cannot be undone/)).toBeInTheDocument();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Cancel" }));
    expect(calls).toEqual([]);

    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Delete" }));
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Delete task" }));
    expect(within(card("w-1")).getByRole("button", { name: "Deleting…" })).toBeDisabled();
    await waitFor(() => expect(calls[0]).toMatchObject({ method: "DELETE", url: "/api/work/w-1" }));
    act(() => store.getState().workChanged([base[1]]));
    expect(ids()).toEqual(["w-2"]);
  });

  test("a refused delete shows why on the confirmation", async () => {
    refuse["DELETE /api/work/w-1"] = { status: 404, detail: "unknown item" };
    show();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Delete" }));
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Delete task" }));
    expect(await within(card("w-1")).findByRole("alert")).toHaveTextContent("unknown item");
    expect(within(card("w-1")).getByRole("button", { name: "Delete task" })).toBeEnabled();
  });
});

describe("comments", () => {
  test("shows the comments fetched for the task and posts a new one", async () => {
    const { store } = show();
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Comments" }));
    expect(await within(card("w-1")).findByText("On it.")).toBeInTheDocument();

    const box = within(card("w-1")).getByLabelText("Add a comment");
    fireEvent.change(box, { target: { value: "Thanks" } });
    fireEvent.click(within(card("w-1")).getByRole("button", { name: "Add comment" }));
    expect(within(card("w-1")).getByRole("button", { name: "Posting…" })).toBeDisabled();
    await waitFor(() => expect(calls[0]).toMatchObject({ method: "POST", url: "/api/work/w-1/comments", body: { body: "Thanks" } }));

    act(() => store.getState().workChanged([workItem("w-1", { comment_count: 1 }), base[1]]));
    await waitFor(() => expect(within(card("w-1")).getByRole("button", { name: "Add comment" })).toBeDisabled());
    expect(store.getState().workOps).toEqual({});
  });
});
