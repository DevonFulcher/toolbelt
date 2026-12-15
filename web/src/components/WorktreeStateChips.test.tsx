import { render, screen } from "@testing-library/react";
import { describe, expect, test } from "vitest";
import type { WorktreeGitState } from "../api/generated";
import { WorktreeStateChips } from "./WorktreeStateChips";

const state = (over: Partial<WorktreeGitState> = {}): WorktreeGitState => ({
  operation: null,
  conflicted: 0,
  staged: 0,
  modified: 0,
  deleted: 0,
  renamed: 0,
  untracked: 0,
  ahead: null,
  behind: null,
  ...over,
});

describe("WorktreeStateChips", () => {
  test("a worktree with nothing to say reads clean", () => {
    render(<WorktreeStateChips state={state()} />);
    expect(screen.getByText("clean")).toBeInTheDocument();
  });

  test("names the operation and each kind of change, and the distance from the upstream", () => {
    render(
      <WorktreeStateChips
        state={state({
          operation: "rebase",
          conflicted: 2,
          staged: 1,
          modified: 3,
          untracked: 4,
          ahead: 5,
          behind: 1,
        })}
      />,
    );
    for (const text of [
      "mid-rebase",
      "2 conflicted",
      "1 staged",
      "3 modified",
      "4 untracked",
      "↑5",
      "↓1",
    ]) {
      expect(screen.getByText(text)).toBeInTheDocument();
    }
    expect(screen.queryByText("clean")).toBeNull();
    expect(screen.queryByText(/deleted|renamed/)).toBeNull();
  });
});
