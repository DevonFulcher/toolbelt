import { fireEvent, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { SelfAct, SelfFinding, SelfReview } from "../api/generated";
import { branch, noPr, NOW, snapshot } from "../testing/fixtures";
import { renderWith } from "../testing/render";
import { App } from "./App";

afterEach(() => {
  vi.unstubAllGlobals();
});

const finding = (id: string, over: Partial<SelfFinding> = {}): SelfFinding => ({
  id,
  created_at: "2026-12-15T12:00:00+00:00",
  period: "2026-12-14 12:00 to 2026-12-15 12:00 UTC",
  worked_well: [`Run ${id} finished for $0.40`],
  did_not_work: ["Repeated the restart rule"],
  recommendation: "Add the rule to **AGENTS.md**.",
  run_id: `run-${id}`,
  model: "claude-sonnet-5-5",
  act: null,
  ...over,
});

const review = (findings: SelfFinding[], over: Partial<SelfReview> = {}): SelfReview => ({
  findings,
  status: "The next review is due.",
  running: false,
  last_run_at: "2026-12-15T12:00:00+00:00",
  last_run_state: "succeeded",
  last_run_error: null,
  last_run_id: "run-last",
  next_run_at: "2026-12-16T12:00:00+00:00",
  cadence_hours: 24,
  ...over,
});

function serve(initial: SelfReview) {
  const posts: string[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      if (init?.method === "POST") {
        posts.push(url);
        return { ok: true, status: 202, json: async () => ({ run_id: "r" }) };
      }
      return { ok: true, status: 200, json: async () => initial };
    }),
  );
  return posts;
}

const show = () => renderWith(<App clock={() => NOW} />, snapshot([branch(1, "devon/a", { status: noPr() })]), { search: "?view=self" });

describe("the self view", () => {
  test("lists the findings with the recommendation as markdown and a link to the run", async () => {
    serve(review([finding("1"), finding("2", { did_not_work: ["pnpm test ran six times"] })]));
    show();

    expect(await screen.findByText("Run 1 finished for $0.40")).toBeInTheDocument();
    expect(screen.getByText("pnpm test ran six times")).toBeInTheDocument();
    expect(screen.getAllByText("AGENTS.md")[0].tagName).toBe("STRONG");
    expect(screen.getAllByRole("link", { name: "Chat" })[0]).toHaveAttribute("href", "?view=agents&run=run-1");
    expect(screen.getByText(/Last review:/)).toBeInTheDocument();
  });

  test("says so when there are no findings", async () => {
    serve(review([], { last_run_at: null, last_run_state: null, last_run_id: null, next_run_at: null }));
    show();

    expect(await screen.findByText(/No findings yet/)).toBeInTheDocument();
  });

  test("Run now disables the button at once and posts", async () => {
    const posts = serve(review([finding("1")]));
    show();

    const button = await screen.findByRole("button", { name: "Run now" });
    fireEvent.click(button);

    expect(screen.getByRole("button", { name: "Starting…" })).toBeDisabled();
    await waitFor(() => expect(posts).toEqual(["/api/self/run"]));
  });

  test("a running review keeps the button disabled", async () => {
    serve(review([finding("1")], { running: true, status: "Reviewing the last 24 hours of sessions…" }));
    show();

    expect(await screen.findByRole("button", { name: "Reviewing…" })).toBeDisabled();
  });

  describe("acting on a finding", () => {
    const act = (over: Partial<SelfAct> = {}): SelfAct => ({
      run_id: "act-1",
      state: "succeeded",
      summary: "Added the rule to AGENTS.md.",
      error: null,
      started_at: "2026-12-15T13:00:00+00:00",
      ended_at: "2026-12-15T13:05:00+00:00",
      can_retry: false,
      ...over,
    });

    test("Act on this posts for the finding and says Starting… until the run shows", async () => {
      const posts = serve(review([finding("1")]));
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Act on this" }));

      expect(screen.getByRole("button", { name: "Starting…" })).toBeDisabled();
      await waitFor(() => expect(posts).toEqual(["/api/self/findings/1/act"]));
    });

    test("a refusal is shown and the button comes back", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(async (_url: string, init?: RequestInit) =>
          init?.method === "POST"
            ? { ok: false, status: 409, json: async () => ({ detail: "An act run is working already." }) }
            : { ok: true, status: 200, json: async () => review([finding("1")]) },
        ),
      );
      show();

      fireEvent.click(await screen.findByRole("button", { name: "Act on this" }));

      expect(await screen.findByText("An act run is working already.")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Act on this" })).toBeEnabled();
    });

    test("a working run disables the button and links to its chat", async () => {
      serve(review([finding("1", { act: act({ state: "running", summary: null, ended_at: null }) })]));
      show();

      expect(await screen.findByRole("button", { name: "Acting…" })).toBeDisabled();
      expect(screen.getByText("Running")).toBeInTheDocument();
      expect(screen.getAllByRole("link", { name: "Chat" }).map((a) => a.getAttribute("href"))).toContain(
        "?view=agents&run=act-1",
      );
    });

    test("a finished run shows its report and cannot be acted on again", async () => {
      serve(review([finding("1", { act: act() })]));
      show();

      expect(await screen.findByText("Added the rule to AGENTS.md.")).toBeInTheDocument();
      expect(screen.getByText("Acted")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Act/ })).toBeNull();
    });

    test("a failed run shows its error and allows acting again", async () => {
      serve(review([finding("1", { act: act({ state: "failed", summary: null, error: "boom", can_retry: true }) })]));
      show();

      expect(await screen.findByText("boom")).toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Act again" })).toBeEnabled();
    });
  });
});
