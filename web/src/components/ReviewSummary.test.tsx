import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import type { ReviewComment, ReviewCommentList } from "../api/generated";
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
  state: "sending",
  reply: null,
  error: null,
  run_id: null,
  outdated: false,
  ...over,
});

const commentList = (over: Partial<ReviewCommentList> = {}): ReviewCommentList => ({
  comments: [comment(1), comment(2, { path: "b.py", body: "Rename", outdated: true })],
  target: "personal",
  submitting: null,
  reason: null,
  ...over,
});

const outcome = (over: Partial<ReviewOutcome>): ReviewOutcome => ({ n: 1, state: "done", reason: null, url: null, ...over });

function panel(over: Partial<Parameters<typeof ReviewSummary>[0]> = {}) {
  const props = {
    commentList: commentList(),
    order: ["a.py", "b.py"],
    outcome: null,
    inView: "a.py",
    onJump: vi.fn(),
    onSubmit: vi.fn(() => Promise.resolve()),
    onApproveAll: vi.fn(() => Promise.resolve()),
    fileCount: 2,
    ...over,
  };
  const view = render(<ReviewSummary {...props} />);
  return { props, view, rerender: (next: Partial<typeof props>) => view.rerender(<ReviewSummary {...props} {...next} />) };
}

describe("the review summary panel", () => {
  test("lists the comments by file, marks an outdated one, and a click jumps to the line", () => {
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
    expect(screen.getByRole("button", { name: "Acknowledge all files" })).toBeDisabled();
  });

  test("a failure the server reports is shown and the buttons come back", () => {
    const { rerender } = panel();
    fireEvent.change(screen.getByLabelText("Review summary", { selector: "textarea" }), { target: { value: "Please look." } });

    fireEvent.click(screen.getByRole("button", { name: "Request changes" }));
    rerender({ outcome: outcome({ n: 2, state: "failed", reason: "This task already has a PR." }) });

    expect(screen.getByText("This task already has a PR.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeEnabled();
  });

  test("a recorded review clears the summary", () => {
    const { rerender } = panel();
    fireEvent.change(screen.getByLabelText("Review summary", { selector: "textarea" }), { target: { value: "Fine." } });
    fireEvent.click(screen.getByRole("button", { name: "Request changes" }));

    rerender({ outcome: outcome({ n: 2 }) });

    expect(screen.getByText("Review recorded")).toBeInTheDocument();
    expect(screen.getByLabelText("Review summary", { selector: "textarea" })).toHaveValue("");
  });

  test("Acknowledge all files marks every file viewed, says it is approving meanwhile, and submits nothing", async () => {
    let finish: () => void = () => undefined;
    const { props } = panel({ onApproveAll: vi.fn(() => new Promise<void>((resolve) => (finish = resolve))) });

    fireEvent.click(screen.getByRole("button", { name: "Acknowledge all files" }));

    expect(props.onApproveAll).toHaveBeenCalledTimes(1);
    expect(screen.getByRole("button", { name: "Acknowledging…" })).toBeDisabled();
    finish();
    expect(await screen.findByText("All 2 files acknowledged")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Acknowledge all files" })).toBeEnabled();
    expect(props.onSubmit).not.toHaveBeenCalled();
  });

  test("a failure to mark the files is shown on the panel", async () => {
    panel({ onApproveAll: vi.fn(() => Promise.reject(new Error("The server is down."))) });

    fireEvent.click(screen.getByRole("button", { name: "Acknowledge all files" }));

    expect(await screen.findByText("The server is down.")).toBeInTheDocument();
    expect(screen.queryByText(/files acknowledged/)).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Acknowledge all files" })).toBeEnabled();
  });

  test("a request refused by the server is shown at once", async () => {
    panel({ onSubmit: vi.fn(() => Promise.reject(new Error("Write a summary or add a comment first."))) });
    fireEvent.change(screen.getByLabelText("Review summary", { selector: "textarea" }), { target: { value: "x" } });

    fireEvent.click(screen.getByRole("button", { name: "Request changes" }));

    expect(await screen.findByText("Write a summary or add a comment first.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeEnabled();
  });

  test("Request changes needs a summary or a comment", () => {
    panel({ commentList: commentList({ comments: [] }) });

    expect(screen.getByRole("button", { name: "Acknowledge all files" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeDisabled();
  });

  test("Acknowledge all files works on a branch with a PR, where Request changes does not", () => {
    panel({ commentList: commentList({ target: "none", reason: "Request changes is not available: this branch has a PR." }) });

    expect(screen.getByText("Request changes is not available: this branch has a PR.")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Acknowledge all files" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Request changes" })).toBeDisabled();
  });

  test("a review begun before a reload shows in progress", () => {
    panel({ commentList: commentList({ submitting: "request_changes" }) });

    expect(screen.getByRole("button", { name: "Requesting changes…" })).toBeDisabled();
  });
});
