import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { branch, NOW, snapshot } from "../testing/fixtures";
import { renderWith } from "../testing/render";
import { page, prompt, runHeader, said } from "../testing/runChatFixtures";
import { workItem } from "../testing/workFixtures";
import { App } from "./App";

let posts: { url: string; body: unknown }[];
let refuse: { status: number; detail: string } | null;

beforeEach(() => {
  posts = [];
  refuse = null;
  window.localStorage.clear();
  Element.prototype.scrollIntoView = vi.fn();
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posts.push({ url, body: JSON.parse(String(init.body)) });
        if (refuse) return new Response(JSON.stringify({ detail: refuse.detail }), { status: refuse.status });
        return new Response(JSON.stringify({ id: "w-1" }), { status: 202 });
      }
      if (url.includes("/conversation")) {
        return new Response(JSON.stringify(page([prompt(0, "Work on this task."), said(1, "Hello from the chat")], { run: runHeader({ work_item_id: "w-1" }) })));
      }
      return new Response(JSON.stringify({ items: [workItem("w-1", { title: "First" })] }));
    }),
  );
});
afterEach(() => vi.unstubAllGlobals());

function show() {
  const rendered = renderWith(<App clock={() => NOW} />, snapshot([branch(1, "devon/a")]), { search: "?view=tasks" });
  act(() => rendered.store.getState().workChanged([workItem("w-1", { title: "First" })]));
  return rendered;
}

describe("starting a chat from a task", () => {
  test("the form posts the repo and message, reads Starting…, and opens the chat when the task shows it", async () => {
    const { store } = show();
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    const form = screen.getByRole("form", { name: "Start a chat on w-1" });
    fireEvent.change(within(form).getByLabelText("First message (optional)"), { target: { value: "Look at the tests" } });
    fireEvent.submit(form);

    expect(within(form).getByRole("button", { name: "Starting…" })).toBeDisabled();
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].url).toBe("/api/work/w-1/chat");
    expect(posts[0].body).toMatchObject({ text: "Look at the tests" });
    expect(typeof (posts[0].body as { repo_id: number }).repo_id).toBe("number");
    // Accepted: the form stays until the server's list shows the chat.
    expect(screen.getByRole("form", { name: "Start a chat on w-1" })).toBeInTheDocument();

    act(() =>
      store.getState().workChanged([
        workItem("w-1", { title: "First", chats: [{ run_id: "r1", state: "running", started_at: "2026-10-20T10:00:00Z", repo: "api", branch: null, messages: 1 }] }),
      ]),
    );
    expect(await screen.findByText("Hello from the chat")).toBeInTheDocument();
    expect(store.getState().view.run).toBe("r1");
    // The chat header links back to the task.
    expect(screen.getByRole("link", { name: "task w-1" })).toBeInTheDocument();
  });

  test("the repo picked last is chosen next time", async () => {
    show();
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    const form = screen.getByRole("form", { name: "Start a chat on w-1" });
    const select = within(form).getByLabelText("Repo") as HTMLSelectElement;
    fireEvent.submit(form);
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(window.localStorage.getItem("tt-ui-chat-repo")).toBe(select.value);
  });

  test("a failure event shows its reason on the card and keeps the form", async () => {
    const { store } = show();
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    const form = screen.getByRole("form", { name: "Start a chat on w-1" });
    fireEvent.submit(form);
    await waitFor(() => expect(posts).toHaveLength(1));
    act(() => store.getState().workFailed("w-1", "The repo has no worktree room."));
    expect(await within(form).findByText("The repo has no worktree room.")).toBeInTheDocument();
    expect(within(form).getByRole("button", { name: "Start chat" })).toBeEnabled();
  });

  test("a refusal shows its reason", async () => {
    refuse = { status: 422, detail: "The task is closed." };
    show();
    fireEvent.click(screen.getByRole("button", { name: "Start chat" }));
    fireEvent.submit(screen.getByRole("form", { name: "Start a chat on w-1" }));
    expect(await screen.findByText("The task is closed.")).toBeInTheDocument();
  });

  test("a task lists its chats as links to their pages", () => {
    const { store } = renderWith(<App clock={() => NOW} />, snapshot([branch(1, "devon/a")]), { search: "?view=tasks" });
    act(() =>
      store.getState().workChanged([
        workItem("w-1", { chats: [{ run_id: "r9", state: "succeeded", started_at: "2026-10-20T10:00:00Z", repo: "api", branch: "devon/x", messages: 3 }] }),
      ]),
    );
    const list = screen.getByRole("list", { name: "Chats" });
    expect(within(list).getByRole("link", { name: "Chat: api devon/x" })).toHaveAttribute("href", "?view=agents&run=r9");
    expect(within(list).getByText("3 messages")).toBeInTheDocument();
  });

  test("a closed task cannot start a chat", () => {
    const { store } = renderWith(<App clock={() => NOW} />, snapshot([branch(1, "devon/a")]), { search: "?view=tasks&status=all" });
    act(() => store.getState().workChanged([workItem("w-1", { status: "closed" })]));
    expect(screen.queryByRole("button", { name: "Start chat" })).not.toBeInTheDocument();
  });
});
