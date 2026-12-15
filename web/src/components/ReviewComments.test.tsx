import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import type { ReviewComment, ReviewThread } from "../api/generated";
import { renderWith } from "../testing/render";
import {
  CommentCard,
  CommentForm,
  ThreadCard,
  type CommentActions,
} from "./ReviewComments";

const sent: ReviewComment = {
  id: 7,
  path: "a.py",
  old_path: null,
  side: "new",
  start_line: 3,
  end_line: 5,
  body: "Why?",
  state: "sending",
  reply: null,
  error: null,
  run_id: null,
  outdated: false,
};

const actions = (over: Partial<CommentActions> = {}): CommentActions => ({
  add: vi.fn(() => Promise.resolve()),
  sendAgain: vi.fn(() => Promise.resolve()),
  remove: vi.fn(() => Promise.resolve()),
  ...over,
});

describe("CommentForm", () => {
  test("saves the text with the button or Cmd-Enter, and says it is sending", async () => {
    let finish: () => void = () => undefined;
    const onSubmit = vi.fn(
      () => new Promise<void>((resolve) => (finish = resolve)),
    );
    render(
      <CommentForm
        placeholder="Comment on line 3"
        save="Comment"
        saving="Sending…"
        onSubmit={onSubmit}
        onCancel={() => {}}
      />,
    );

    expect(screen.getByRole("button", { name: "Comment" })).toBeDisabled();
    fireEvent.change(screen.getByPlaceholderText("Comment on line 3"), {
      target: { value: "Why?" },
    });
    fireEvent.keyDown(screen.getByPlaceholderText("Comment on line 3"), {
      key: "Enter",
      metaKey: true,
    });

    expect(onSubmit).toHaveBeenCalledWith("Why?");
    expect(screen.getByRole("button", { name: "Sending…" })).toBeDisabled();
    finish();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled(),
    );
  });

  test("shows why a save failed and keeps the text; Escape cancels", async () => {
    const onCancel = vi.fn();
    render(
      <CommentForm
        placeholder="c"
        save="Comment"
        saving="Sending…"
        onSubmit={() => Promise.reject(new Error("file has no lines 9-9"))}
        onCancel={onCancel}
      />,
    );
    fireEvent.change(screen.getByPlaceholderText("c"), {
      target: { value: "Hi" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));

    expect(
      await screen.findByText("file has no lines 9-9"),
    ).toBeInTheDocument();
    expect(screen.getByPlaceholderText("c")).toHaveValue("Hi");
    fireEvent.keyDown(screen.getByPlaceholderText("c"), { key: "Escape" });
    expect(onCancel).toHaveBeenCalled();
  });
});

describe("CommentCard", () => {
  test("shows where the comment is and that it is being sent, with nothing to press meanwhile", () => {
    render(<CommentCard comment={sent} actions={actions()} />);

    expect(screen.getByText("lines 3-5")).toBeInTheDocument();
    expect(screen.getByText("Sending…")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  test("says an agent is being started when the comment starts the branch's first session", () => {
    render(
      <CommentCard
        comment={{ ...sent, state: "starting" }}
        actions={actions()}
      />,
    );

    expect(screen.getByText("Starting an agent…")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });

  test("shows the agent working, then its answer, and dismisses the comment saying so while it does", () => {
    const remove = vi.fn(() => new Promise<void>(() => undefined));
    const view = render(
      <CommentCard
        comment={{ ...sent, state: "working" }}
        actions={actions({ remove })}
      />,
    );
    expect(screen.getByText("Agent working…")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();

    view.rerender(
      <CommentCard
        comment={{
          ...sent,
          state: "answered",
          reply: "Because the fixture says so.",
        }}
        actions={actions({ remove })}
      />,
    );
    expect(
      screen.getByText("Because the fixture says so."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));

    expect(remove).toHaveBeenCalledWith(7);
    expect(screen.getByRole("button", { name: "Dismissing…" })).toBeDisabled();
  });

  test("renders the agent's reply as markdown and links to its conversation", () => {
    const reply =
      "The file adds **three** env sources.\n\n1. `ACA_HMAC_AUTH_SECRET`\n2. `THREAD_EXPORTS_DIR`";
    renderWith(
      <CommentCard
        comment={{ ...sent, state: "answered", reply, run_id: "run-9" }}
        actions={actions({})}
      />,
      null,
    );
    expect(screen.getByText("three").tagName).toBe("STRONG");
    expect(screen.getByText("THREAD_EXPORTS_DIR").tagName).toBe("CODE");
    expect(screen.getByRole("link", { name: "Chat" })).toHaveAttribute(
      "href",
      "?view=agents&run=run-9",
    );
  });

  test("shows why a comment failed and sends it again", async () => {
    const sendAgain = vi.fn(() => Promise.resolve());
    render(
      <CommentCard
        comment={{
          ...sent,
          state: "failed",
          error: "A person holds this task.",
        }}
        actions={actions({ sendAgain })}
      />,
    );

    expect(screen.getByText("A person holds this task.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Try again" }));

    expect(sendAgain).toHaveBeenCalledWith(7);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Try again" })).toBeEnabled(),
    );
  });

  test("marks an outdated comment", () => {
    render(
      <CommentCard comment={{ ...sent, outdated: true }} actions={actions()} />,
    );

    expect(screen.getByText("Outdated")).toBeInTheDocument();
  });
});

describe("ThreadCard", () => {
  test("shows a thread already on the PR, read-only, with whether it is resolved", () => {
    const thread: ReviewThread = {
      path: "a.py",
      line: 4,
      side: "old",
      resolved: true,
      outdated: false,
      comments: [
        { author: "pat", body: "Hm" },
        { author: "sam", body: "Fixed" },
      ],
    };
    render(<ThreadCard thread={thread} />);

    expect(screen.getByText("line 4 (old)")).toBeInTheDocument();
    expect(screen.getByText("Resolved")).toBeInTheDocument();
    expect(screen.getByText("pat")).toBeInTheDocument();
    expect(screen.queryByRole("button")).toBeNull();
  });
});
