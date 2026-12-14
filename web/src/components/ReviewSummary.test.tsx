import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import type { ReviewComment, ReviewDrafts } from "../api/generated";
import type { ReviewOutcome } from "../logic/reviewComments";
import { ReviewSummary } from "./ReviewSummary";

const comment = (id: number, over: Partial<ReviewComment> = {}): ReviewComment => ({
  id,
  path: "a.py",
  old_path: null,
  side: "new",
  start_line: 3,
  end_line: 3,
  body: "Why?",
  outdated: false,
  ...over,
});

const drafts = (over: Partial<ReviewDrafts> = {}): ReviewDrafts => ({
  comments: [comment(1), comment(2, { path: "b.py", body: "Rename", outdated: true })],
  target: "pr",
  pr_url: "https://github.com/o/r/pull/9",
  submitting: null,
  reason: null,
  ...over,
});

const outcome = (over: Partial<ReviewOutcome>): ReviewOutcome => ({ n: 1, state: "done", reason: null, url: null, ...over });

function panel(over: Partial<Parameters<typeof ReviewSummary>[0]> = {}) {
  const props = {
    drafts: drafts(),
    order: ["a.py", "b.py"],
    outcome: null,
    inView: "a.py",
    onJump: vi.fn(),
    onSubmit: vi.fn(() => Promise.resolve()),
    ...over,
  };
  const view = render(<ReviewSummary {...props} />);
  return { props, view, rerender: (next: Partial<typeof props>) => view.rerender(<ReviewSummary {...props} {...next} />) };
}

describe("the review summary panel", () => {
  test("lists the drafts by file, marks an outdated one, and a click jumps to the line", () => {
    const { props } = panel();

    expect(screen.getByText("a.py")).toBeInTheDocument();
    expect(screen.getByText("b.py")).toBeInTheDocument();
    expect(screen.getByText("Outdated")).toBeInTheDocument();
    fireEvent.click(screen.getAllByRole("button", { name: "line 3" })[0]);
    expect(props.onJump).toHaveBeenCalledWith(expect.objectContaining({ id: 1 }));
  });

  test("sends the verdict with the summary and the file in view, and says what it is doing until the server answers", async () => {
    const { props } = panel();

    fireEvent.change(screen.getByLabelText("Review summary", { selector: "textarea" }), { target: { value: "Please look." } });
    fireEvent.click(screen.getByRole("button", { name: "Request changes" }));

    expect(props.onSubmit).toHaveBeenCalledWith("request_changes", "Please look.", "a.py");
    expect(screen.getByRole("button", { name: "Requesting changes…" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Comment" })).toBeDisabled();
  });

  test("a comment says Posting review… and the failure the server reports is shown and the buttons come back", () => {
    const { rerender } = panel();

    fireEvent.click(screen.getByRole("button", { name: "Comment" }));
    expect(screen.getByRole("button", { name: "Posting review…" })).toBeInTheDocument();

    rerender({ outcome: outcome({ n: 2, state: "failed", reason: "GitHub POST failed: 422" }) });

    expect(screen.getByText("GitHub POST failed: 422")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled();
  });

  test("a posted review clears the summary and links to the review", () => {
    const { rerender } = panel();
    fireEvent.change(screen.getByLabelText("Review summary", { selector: "textarea" }), { target: { value: "Fine." } });
    fireEvent.click(screen.getByRole("button", { name: "Approve" }));

    rerender({ outcome: outcome({ n: 2, url: "https://github.com/o/r/pull/9#review-1" }) });

    expect(screen.getByRole("link", { name: "https://github.com/o/r/pull/9#review-1" })).toBeInTheDocument();
    expect(screen.getByLabelText("Review summary", { selector: "textarea" })).toHaveValue("");
  });

  test("a request refused by the server is shown at once", async () => {
    panel({ onSubmit: vi.fn(() => Promise.reject(new Error("Write a summary or add a comment first."))) });

    fireEvent.click(screen.getByRole("button", { name: "Approve" }));

    expect(await screen.findByText("Write a summary or add a comment first.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
  });

  test("Request changes and Comment need a summary or a comment", () => {
    panel({ drafts: drafts({ comments: [] }) });

    expect(screen.getByRole("button", { name: "Approve" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Comment" })).toBeDisabled();
  });

  test("a branch awaiting its personal review has no Comment button and a branch with nowhere to go has no live buttons", () => {
    const { view } = panel({ drafts: drafts({ target: "personal", pr_url: null }) });
    expect(screen.queryByRole("button", { name: "Comment" })).toBeNull();
    expect(screen.getByRole("button", { name: "Approve all files" })).toBeEnabled();
    view.unmount();

    panel({ drafts: drafts({ target: "none", pr_url: null, reason: "No open PR." }) });
    expect(screen.getByText("No open PR.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Approve" })).toBeDisabled();
  });

  test("a review begun before a reload shows in progress", () => {
    panel({ drafts: drafts({ submitting: "comment" }) });

    expect(screen.getByRole("button", { name: "Posting review…" })).toBeDisabled();
  });
});
