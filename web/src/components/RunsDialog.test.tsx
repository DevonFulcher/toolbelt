import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { AgentRunInfo } from "../api/generated";
import type { ConversationPage } from "../logic/runChat/types";
import { event, page, prompt, runHeader, said, tool } from "../testing/runChatFixtures";
import { renderWith } from "../testing/render";
import { RunsDialog } from "./RunsDialog";

afterEach(() => {
  vi.unstubAllGlobals();
});

const run = (id: string, state: AgentRunInfo["state"] = "succeeded"): AgentRunInfo => ({
  run_id: id,
  id: "1:devon/c",
  repo: "api",
  branch: "devon/c",
  trigger: "fix_ci",
  issues: [],
  model: "claude-haiku-5-5",
  state,
  started_at: "2026-10-13T16:50:00+00:00",
  ended_at: state === "running" ? null : "2026-10-13T16:55:00+00:00",
  turns: 4,
  cost_usd: 0.0213,
  summary: "Re-ran the flaky job.",
  error: null,
  result: null,
  work_item_id: null,
  activity: null,
});

function serve(bodies: Record<string, ConversationPage | { fail: number }>) {
  const fetchMock = vi.fn(async (url: string) => {
    const match = Object.entries(bodies).find(([id]) => url.includes(`/runs/${id}/conversation`));
    const body = match?.[1];
    if (body !== undefined && "fail" in body) return { ok: false, status: body.fail, json: async () => ({ detail: "no transcript" }) };
    return { ok: true, status: 200, json: async () => body ?? {} };
  });
  vi.stubGlobal("fetch", fetchMock);
  return fetchMock;
}

const open = (runs: AgentRunInfo[]) => renderWith(<RunsDialog branch="devon/c" runs={runs} onClose={() => undefined} />, null);

describe("the runs dialog conversation", () => {
  test("shows the selected run's messages in order, with tool calls folded, beside the Chat link", async () => {
    serve({
      r1: page([prompt(0, "Fix CI"), said(1, "Looking at **CI**"), tool(2, "Bash", { command: "git status" }, "clean tree")], { run: runHeader() }),
    });
    open([run("r1")]);
    const log = await screen.findByRole("log", { name: "Conversation" });
    expect(within(log).getByRole("button", { name: /Task prompt/ })).toBeInTheDocument();
    expect(within(log).getByText("CI").tagName).toBe("STRONG");
    const call = within(log).getByRole("button", { name: /Bash\s*git status/ });
    expect(call).toHaveAttribute("aria-expanded", "false");
    expect(within(log).queryByText("clean tree")).not.toBeInTheDocument();
    await userEvent.click(call);
    expect(within(log).getByText("clean tree")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Chat" })).toHaveAttribute("href", "?view=agents&run=r1");
  });

  test("says it is waiting when the run has no messages yet", async () => {
    serve({ r1: page([], { running: true, run: runHeader({ state: "running", ended_at: null }) }) });
    open([run("r1", "running")]);
    expect(await screen.findByText("Waiting for the first message…")).toBeInTheDocument();
  });

  test("shows a failed load on the dialog", async () => {
    serve({ r1: { fail: 500 } });
    open([run("r1")]);
    expect(await screen.findByRole("alert")).toHaveTextContent("Could not load the conversation");
  });

  test("picking another run loads its conversation", async () => {
    const fetchMock = serve({
      r1: page([prompt(0, "first"), said(1, "from the first run")], { run: runHeader({ run_id: "r1" }) }),
      r2: page([prompt(0, "second"), said(1, "from the second run")], { run: runHeader({ run_id: "r2" }) }),
    });
    open([run("r1"), run("r2")]);
    expect(await screen.findByText("from the first run")).toBeInTheDocument();
    await userEvent.click(within(screen.getByRole("list", { name: "Runs" })).getAllByRole("button")[1]);
    expect(await screen.findByText("from the second run")).toBeInTheDocument();
    expect(screen.queryByText("from the first run")).not.toBeInTheDocument();
    expect(fetchMock.mock.calls.some(([url]) => String(url).includes("/runs/r2/conversation"))).toBe(true);
  });

  test("a live event adds the next message while the run is working", async () => {
    serve({ r1: page([prompt(0, "go")], { running: true, run: runHeader({ state: "running", ended_at: null }) }) });
    const { store } = open([run("r1", "running")]);
    await screen.findByRole("log", { name: "Conversation" });
    expect(screen.getByRole("status", { name: "The agent is working" })).toBeInTheDocument();
    act(() => {
      store.getState().runChatEvent(event([said(1, "now fixing it")], { running: true, run: runHeader({ state: "running", ended_at: null }) }));
    });
    expect(await screen.findByText("now fixing it")).toBeInTheDocument();
  });
});
