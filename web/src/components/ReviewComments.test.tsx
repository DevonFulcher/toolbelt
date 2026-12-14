import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import type { ReviewComment, ReviewThread } from "../api/generated";
import { CommentCard, CommentForm, ThreadCard, type CommentActions } from "./ReviewComments";

const draft: ReviewComment = {
  id: 7,
  path: "a.py",
  old_path: null,
  side: "new",
  start_line: 3,
  end_line: 5,
  body: "Why?",
  outdated: false,
};

const actions = (over: Partial<CommentActions> = {}): CommentActions => ({
  add: vi.fn(() => Promise.resolve()),
  edit: vi.fn(() => Promise.resolve()),
  remove: vi.fn(() => Promise.resolve()),
  ...over,
});

describe("CommentForm", () => {
  test("saves the text with the button or Cmd-Enter, and says it is saving", async () => {
    let finish: () => void = () => undefined;
    const onSubmit = vi.fn(() => new Promise<void>((resolve) => (finish = resolve)));
    render(<CommentForm placeholder="Comment on line 3" save="Comment" saving="Saving…" onSubmit={onSubmit} onCancel={() => {}} />);

    expect(screen.getByRole("button", { name: "Comment" })).toBeDisabled();
    fireEvent.change(screen.getByPlaceholderText("Comment on line 3"), { target: { value: "Why?" } });
    fireEvent.keyDown(screen.getByPlaceholderText("Comment on line 3"), { key: "Enter", metaKey: true });

    expect(onSubmit).toHaveBeenCalledWith("Why?");
    expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();
    finish();
    await waitFor(() => expect(screen.getByRole("button", { name: "Comment" })).toBeEnabled());
  });

  test("shows why a save failed and keeps the text; Escape cancels", async () => {
    const onCancel = vi.fn();
    render(
      <CommentForm
        placeholder="c"
        save="Comment"
        saving="Saving…"
        onSubmit={() => Promise.reject(new Error("file has no lines 9-9"))}
        onCancel={onCancel}
      />,
    );
    fireEvent.change(screen.getByPlaceholderText("c"), { target: { value: "Hi" } });
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));

    expect(await screen.findByText("file has no lines 9-9")).toBeInTheDocument();
    expect(screen.getByPlaceholderText("c")).toHaveValue("Hi");
    fireEvent.keyDown(screen.getByPlaceholderText("c"), { key: "Escape" });
    expect(onCancel).toHaveBeenCalled();
  });
});

describe("CommentCard", () => {
  test("shows where the draft is and deletes it, saying so while it does", () => {
    const remove = vi.fn(() => new Promise<void>(() => undefined));
    render(<CommentCard comment={draft} actions={actions({ remove })} />);

    expect(screen.getByText("lines 3-5")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Delete" }));

    expect(remove).toHaveBeenCalledWith(7);
    expect(screen.getByRole("button", { name: "Deleting…" })).toBeDisabled();
  });

  test("edits the text in place", async () => {
    const edit = vi.fn(() => Promise.resolve());
    render(<CommentCard comment={draft} actions={actions({ edit })} />);

    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    fireEvent.change(screen.getByLabelText("Comment"), { target: { value: "Why not?" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(edit).toHaveBeenCalledWith(7, "Why not?");
    await waitFor(() => expect(screen.queryByLabelText("Comment")).toBeNull());
  });

  test("marks an outdated draft", () => {
    render(<CommentCard comment={{ ...draft, outdated: true }} actions={actions()} />);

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
