import {
  act,
  fireEvent,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { ConversationPage } from "../../logic/runChat/types";
import {
  event,
  page,
  prompt,
  runHeader,
  said,
  thought,
  tool,
} from "../../testing/runChatFixtures";
import { branch, noPr, NOW, snapshot } from "../../testing/fixtures";
import { agents } from "../../testing/agentsFixtures";
import { renderWith } from "../../testing/render";
import { App } from "../App";
import { RunChatView } from "./RunChatPage";

afterEach(() => {
  vi.unstubAllGlobals();
});

type Reply = { ok: boolean; status: number; body: unknown };
function serve(
  initial: ConversationPage,
  options: { send?: Reply; earlier?: ConversationPage } = {},
) {
  const calls: { url: string; init?: RequestInit }[] = [];
  const fetchMock = vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init });
    if (url.includes("/messages")) {
      const reply = options.send ?? { ok: true, status: 202, body: {} };
      return {
        ok: reply.ok,
        status: reply.status,
        json: async () => reply.body,
      };
    }
    if (url.includes("/conversation")) {
      const body =
        url.includes("before=") && options.earlier ? options.earlier : initial;
      return { ok: true, status: 200, json: async () => body };
    }
    if (url === "/api/agents")
      return { ok: true, status: 200, json: async () => agents() };
    if (url === "/api/agents/definitions")
      return { ok: true, status: 200, json: async () => ({ definitions: [] }) };
    if (url === "/api/work")
      return { ok: true, status: 200, json: async () => ({ items: [] }) };
    return { ok: true, status: 200, json: async () => ({}) };
  });
  vi.stubGlobal("fetch", fetchMock);
  return { fetchMock, calls };
}

const show = () => renderWith(<RunChatView runId="r1" />, null);

const long = Array.from({ length: 30 }, (_, i) => `line ${i}`).join("\n");

describe("the run chat", () => {
  test("shows the run's facts, the folded task prompt, markdown, thinking, and how it ended", async () => {
    serve(
      page([
        prompt(0, "Fix CI\nplease\nnow"),
        thought(1, "pondering"),
        said(2, "Here is **done** with `code`\n\n```sh\nls -la\n```"),
      ]),
    );
    show();
    expect(await screen.findByText("devon/c")).toBeInTheDocument();
    expect(screen.getByText("claude-haiku-5-5")).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "acme/api/pull/7" }),
    ).toHaveAttribute("href", "https://github.com/acme/api/pull/7");
    // The task prompt is folded.
    const fold = screen.getByRole("button", {
      name: /Task prompt \(3 lines\)/,
    });
    expect(fold).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByText(/please/)).not.toBeInTheDocument();
    await userEvent.click(fold);
    expect(screen.getByText(/please/)).toBeInTheDocument();
    // Agent text is markdown.
    expect(screen.getByText("done").tagName).toBe("STRONG");
    expect(screen.getByText("ls -la")).toBeInTheDocument();
    // Thinking is folded.
    expect(screen.queryByText("pondering")).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /Thinking/ }));
    expect(screen.getByText("pondering")).toBeInTheDocument();
    // The end card.
    const end = screen.getByRole("region", { name: "How the run ended" });
    expect(within(end).getByText("two").tagName).toBe("STRONG");
  });

  test("the end card leaves out a summary that repeats the message just above it", async () => {
    serve(
      page([prompt(0, "go"), said(1, "All done.")], {
        run: runHeader({ summary: "All done." }),
      }),
    );
    show();
    await screen.findByText("All done.");
    const end = screen.getByRole("region", { name: "How the run ended" });
    expect(within(end).queryByText("All done.")).not.toBeInTheDocument();
    expect(within(end).getByText("finished")).toBeInTheDocument();
  });

  test("tool calls are rows with the key argument; many fold into one line; results clip and errors are marked", async () => {
    serve(
      page([
        prompt(0, "go"),
        tool(1, "Bash", { command: "git status" }, long),
        tool(2, "Read", { file_path: "/a/b.py" }, "content"),
        tool(
          3,
          "Edit",
          { file_path: "/a/b.py", old_string: "old", new_string: "new" },
          "edited",
        ),
        tool(4, "Bash", { command: "false" }, "boom", { is_error: true }),
      ]),
    );
    show();
    const group = await screen.findByRole("button", { name: /4 tool calls/ });
    expect(group).toHaveTextContent(
      "ran 2 commands, read 1 file, edited 1 file · 1 failed",
    );
    expect(screen.queryByText("git status")).not.toBeInTheDocument();
    await userEvent.click(group);
    const bash = screen.getByRole("button", { name: /Bash\s*git status/ });
    await userEvent.click(bash);
    expect(screen.getByText(/line 11/)).toBeInTheDocument();
    expect(screen.queryByText(/line 12$/)).not.toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Show all 30 lines" }),
    );
    expect(screen.getByText(/line 29/)).toBeInTheDocument();
    // Edit shows before and after.
    await userEvent.click(
      screen.getByRole("button", { name: /Edit\s*\/a\/b.py/ }),
    );
    expect(screen.getByText("- old")).toBeInTheDocument();
    expect(screen.getByText("+ new")).toBeInTheDocument();
    // A failed call says so.
    expect(screen.getAllByText("failed").length).toBeGreaterThan(0);
  });

  test("a pending call shows a spinner and, with a running run, the typing indicator", async () => {
    serve(
      page([prompt(0, "go"), tool(1, "Bash", { command: "sleep 9" }, null)], {
        running: true,
        run: runHeader({
          state: "running",
          ended_at: null,
          duration_seconds: null,
        }),
      }),
    );
    show();
    await screen.findByText("sleep 9");
    expect(screen.getByRole("status", { name: "Running" })).toBeInTheDocument();
    expect(
      screen.getByRole("status", { name: "The agent is working" }),
    ).toHaveTextContent("working…");
    expect(
      screen.queryByRole("region", { name: "How the run ended" }),
    ).not.toBeInTheDocument();
  });

  test("every entry has its raw JSON", async () => {
    serve(page([prompt(0, "go"), said(1, "hello")]));
    show();
    await screen.findByText("hello");
    await userEvent.click(screen.getAllByRole("button", { name: "Raw" })[0]);
    expect(screen.getByText(/"text": "hello"/)).toBeInTheDocument();
  });
});

describe("the composer", () => {
  test("after the run it says it continues the session; Enter sends, Shift+Enter is a new line", async () => {
    const { calls } = serve(page([prompt(0, "go"), said(1, "done")]));
    show();
    const box = await screen.findByRole("textbox", { name: "Message" });
    expect(box).toHaveAttribute(
      "placeholder",
      expect.stringContaining("continues this session"),
    );
    await waitFor(() => expect(box).toHaveFocus());
    await userEvent.type(box, "first{Shift>}{Enter}{/Shift}second");
    expect(box).toHaveValue("first\nsecond");
    await userEvent.keyboard("{Enter}");
    await waitFor(() =>
      expect(calls.some((c) => c.url.endsWith("/runs/r1/messages"))).toBe(true),
    );
    const post = calls.find((c) => c.url.endsWith("/messages"));
    expect(JSON.parse(String(post?.init?.body))).toEqual({
      text: "first\nsecond",
    });
    expect(box).toHaveValue("");
  });

  test("Ctrl+Enter sends too, and an empty box sends nothing", async () => {
    const { calls } = serve(page([prompt(0, "go")]));
    show();
    const box = await screen.findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "{Enter}");
    expect(calls.some((c) => c.url.includes("/messages"))).toBe(false);
    await userEvent.type(box, "hi{Control>}{Enter}{/Control}");
    await waitFor(() =>
      expect(calls.some((c) => c.url.includes("/messages"))).toBe(true),
    );
  });

  test("the message shows at once, marked sending, and is replaced by the server's entry", async () => {
    // The request never answers, so the "posting" state stays visible.
    let release: () => void = () => undefined;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const fetchMock = vi.fn(async (url: string) => {
      if (url.includes("/messages")) {
        await gate;
        return { ok: true, status: 202, json: async () => ({}) };
      }
      return {
        ok: true,
        status: 200,
        json: async () => page([prompt(0, "go"), said(1, "done")]),
      };
    });
    vi.stubGlobal("fetch", fetchMock);
    const { store } = show();
    const box = await screen.findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "also check lint{Enter}");
    expect(
      await screen.findByRole("button", { name: "Sending…" }),
    ).toBeDisabled();
    expect(screen.getByText("also check lint")).toBeInTheDocument();
    expect(screen.getAllByText("Sending…").length).toBeGreaterThan(0);
    release();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Send" })).toBeInTheDocument(),
    );
    // Still marked sending until the entry arrives, then there is exactly one bubble.
    expect(screen.getByText("Sending…")).toBeInTheDocument();
    act(() => {
      store
        .getState()
        .runChatEvent(
          event([prompt(2, "also check lint", "user")], { running: true }),
        );
    });
    expect(screen.getAllByText("also check lint")).toHaveLength(1);
    expect(screen.queryByText("Sending…")).not.toBeInTheDocument();
  });

  test("a refused send shows the reason and keeps the text", async () => {
    serve(page([prompt(0, "go")]), {
      send: { ok: false, status: 409, body: { detail: "The run is working." } },
    });
    const { store } = show();
    const box = await screen.findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "hello there{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Not sent: The run is working.",
    );
    expect(box).toHaveValue("hello there");
    expect(screen.queryByText("Sending…")).not.toBeInTheDocument();
    expect(store.getState().runChats.r1.pending).toEqual([]);
  });

  test("a failure event after the request was accepted does the same", async () => {
    serve(page([prompt(0, "go")]));
    const { store } = show();
    const box = await screen.findByRole("textbox", { name: "Message" });
    await userEvent.type(box, "hello{Enter}");
    await waitFor(() =>
      expect(store.getState().runChats.r1.pending[0]?.status).toBe("queued"),
    );
    act(() =>
      store
        .getState()
        .runSendFailed("r1", null, "The session could not be resumed."),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "The session could not be resumed.",
    );
    expect(box).toHaveValue("hello");
  });

  test("while the run works the box is off, says why, and offers Stop", async () => {
    const { calls } = serve(
      page([prompt(0, "go")], { running: true, can_message: false }),
    );
    show();
    const box = await screen.findByRole("textbox", { name: "Message" });
    expect(box).toBeDisabled();
    expect(box).toHaveAttribute(
      "placeholder",
      "The agent is working. Stop it to send a message",
    );
    const form = screen.getByRole("form", { name: "Message the agent" });
    await userEvent.click(within(form).getByRole("button", { name: "Stop" }));
    expect(
      await within(form).findByRole("button", { name: "Stopping…" }),
    ).toBeDisabled();
    expect(calls.some((c) => c.url.endsWith("/runs/r1/stop"))).toBe(true);
  });
});

/** The page's scroll metrics, as the test sets them. */
function scrolling(metrics: { top: number; height: number; client: number }) {
  const root = document.documentElement;
  Object.defineProperty(root, "scrollHeight", {
    configurable: true,
    get: () => metrics.height,
  });
  Object.defineProperty(root, "clientHeight", {
    configurable: true,
    get: () => metrics.client,
  });
  Object.defineProperty(root, "scrollTop", {
    configurable: true,
    get: () => metrics.top,
    set: (value: number) => (metrics.top = value),
  });
  return metrics;
}

describe("live entries", () => {
  test("new entries appear and, at the bottom, keep the page at the bottom", async () => {
    serve(page([prompt(0, "go"), said(1, "first")], { running: true }));
    const metrics = scrolling({ top: 0, height: 1000, client: 800 });
    const { store } = show();
    await screen.findByText("first");
    expect(metrics.top).toBe(1000);
    metrics.height = 1400;
    act(() =>
      store
        .getState()
        .runChatEvent(event([said(2, "second")], { running: true })),
    );
    expect(screen.getByText("second")).toBeInTheDocument();
    expect(metrics.top).toBe(1400);
    expect(
      screen.queryByRole("button", { name: /New messages/ }),
    ).not.toBeInTheDocument();
  });

  test("a reader who scrolled up is not moved and gets a New messages button", async () => {
    serve(page([prompt(0, "go"), said(1, "first")], { running: true }));
    const metrics = scrolling({ top: 0, height: 1000, client: 800 });
    const { store } = show();
    await screen.findByText("first");
    metrics.top = 100;
    fireEvent.scroll(window);
    metrics.height = 1400;
    act(() =>
      store
        .getState()
        .runChatEvent(event([said(2, "second")], { running: true })),
    );
    expect(metrics.top).toBe(100);
    await userEvent.click(
      screen.getByRole("button", { name: "New messages ↓" }),
    );
    expect(metrics.top).toBe(1400);
    expect(
      screen.queryByRole("button", { name: /New messages/ }),
    ).not.toBeInTheDocument();
  });

  test("a pending call is filled in by the event that carries its result", async () => {
    serve(
      page([prompt(0, "go"), tool(1, "Bash", { command: "make" }, null)], {
        running: true,
      }),
    );
    const { store } = show();
    await screen.findByRole("status", { name: "Running" });
    act(() =>
      store
        .getState()
        .runChatEvent(
          event([tool(1, "Bash", { command: "make" }, "built")], {
            running: false,
          }),
        ),
    );
    expect(
      screen.queryByRole("status", { name: "Running" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("status", { name: "The agent is working" }),
    ).not.toBeInTheDocument();
  });
});

describe("paging", () => {
  test("Load earlier fetches the entries before the first and puts them above", async () => {
    const { calls } = serve(
      page([said(5, "late one"), said(6, "later")], { has_earlier: true }),
      {
        earlier: page([prompt(3, "the start", "task"), said(4, "early one")], {
          has_earlier: false,
        }),
      },
    );
    scrolling({ top: 0, height: 1000, client: 800 });
    show();
    await screen.findByText("late one");
    await userEvent.click(screen.getByRole("button", { name: "Load earlier" }));
    expect(await screen.findByText("early one")).toBeInTheDocument();
    expect(calls.some((c) => c.url.includes("before=5"))).toBe(true);
    expect(
      screen.queryByRole("button", { name: "Load earlier" }),
    ).not.toBeInTheDocument();
    const log = screen.getByRole("log", { name: "Conversation" });
    const text = log.textContent ?? "";
    expect(text.indexOf("early one")).toBeLessThan(text.indexOf("late one"));
  });

  test("a long transcript draws only the latest items until more are asked for", async () => {
    const entries = Array.from({ length: 400 }, (_, i) =>
      said(i, `message ${i}`),
    );
    serve(page(entries));
    show();
    await screen.findByText("message 399");
    expect(screen.queryByText("message 0")).not.toBeInTheDocument();
    expect(screen.getAllByLabelText("Agent").length).toBe(150);
    await userEvent.click(
      screen.getByRole("button", { name: /Load earlier \(250 more loaded\)/ }),
    );
    expect(screen.getAllByLabelText("Agent").length).toBe(300);
  });
});

describe("the page and its URL", () => {
  test("?view=agents&run=r1 opens the chat; the Chat link of a run opens it, and back returns", async () => {
    serve(page([prompt(0, "go"), said(1, "hi there")]));
    const { url } = renderWith(
      <App clock={() => NOW} />,
      snapshot([branch(1, "devon/a", { status: noPr() })]),
      { search: "?view=agents" },
    );
    const table = await screen.findByRole("region", { name: "Recent runs" });
    await userEvent.click(within(table).getByRole("link", { name: "Chat" }));
    expect(await screen.findByText("hi there")).toBeInTheDocument();
    expect(url.pushes).toContain("/?view=agents&run=r1");
    await userEvent.click(screen.getByRole("link", { name: "← Agents" }));
    expect(
      await screen.findByRole("region", { name: "Recent runs" }),
    ).toBeInTheDocument();
    act(() => url.back());
    expect(await screen.findByText("hi there")).toBeInTheDocument();
  });

  test("the header links to the branch's card and to the task it came from", async () => {
    serve(
      page([prompt(0, "go"), said(1, "hi")], {
        run: runHeader({
          id: "1:devon/a",
          branch: "devon/a",
          work_item_id: "w-9",
        }),
      }),
    );
    const { store } = renderWith(
      <App clock={() => NOW} />,
      snapshot([branch(1, "devon/a", { status: noPr() })]),
      { search: "?view=agents&run=r1" },
    );
    expect(
      await screen.findByRole("link", { name: "devon/a" }),
    ).toHaveAttribute("href", "?root=1%3Adevon%2Fa");
    await userEvent.click(screen.getByRole("link", { name: "task w-9" }));
    expect(store.getState().view).toMatchObject({
      view: "tasks",
      q: "w-9",
      run: "",
    });
    expect(store.getState().view.work.status).toBe("all");
  });

  test("opened from a link directly", async () => {
    serve(
      page([prompt(0, "go"), said(1, "from a link")], { run: runHeader() }),
    );
    renderWith(
      <App clock={() => NOW} />,
      snapshot([branch(1, "devon/a", { status: noPr() })]),
      { search: "?view=agents&run=r1" },
    );
    expect(await screen.findByText("from a link")).toBeInTheDocument();
  });
});
