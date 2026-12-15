import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, test, vi } from "vitest";
import type { ReviewChangedFile, ReviewSinceViewed } from "../api/generated";
import type { ReviewDiffLoader } from "../logic/reviewLoader";
import { ReviewFileCard, type ReviewFileCardProps } from "./ReviewFileCard";
import { ReviewFileTree } from "./ReviewFileTree";

const changed = (path: string, over: Partial<ReviewChangedFile> = {}): ReviewChangedFile => ({
  path,
  old_path: null,
  status: "M",
  added: 3,
  deleted: 1,
  binary: false,
  blob: "a:b",
  ...over,
});

/** A loader that records what the card asks of it and never loads anything. */
function fakeLoader() {
  const calls: string[] = [];
  const idle = { state: "idle" as const };
  const loader = {
    subscribe: () => () => undefined,
    get: () => idle,
    want: (path: string) => calls.push(`want ${path}`),
    unwant: (path: string) => calls.push(`unwant ${path}`),
    retry: (path: string) => calls.push(`retry ${path}`),
  };
  return { calls, loader: loader as unknown as ReviewDiffLoader };
}

function card(over: Partial<ReviewFileCardProps> & { file?: ReviewChangedFile } = {}) {
  const { calls, loader } = fakeLoader();
  const props: ReviewFileCardProps = {
    file: changed("src/a.py"),
    revisions: { repo: 1, base: "b", head: "h" },
    loader,
    layout: "split",
    viewed: false,
    since: undefined,
    mode: "branch",
    flipped: false,
    onFlip: vi.fn(),
    near: false,
    comments: [],
    threads: [],
    actions: { add: vi.fn(), sendAgain: vi.fn(), remove: vi.fn() },
    jump: null,
    onViewed: vi.fn(),
    register: vi.fn(),
    onDefinition: vi.fn(),
    onError: vi.fn(),
    ...over,
  };
  const view = render(<ReviewFileCard {...props} />);
  return { calls, props, view, rerender: (next: Partial<ReviewFileCardProps>) => view.rerender(<ReviewFileCard {...props} {...next} />) };
}

describe("ReviewFileCard", () => {
  test("a card far from the screen does not ask for its diff; one near it does", () => {
    const far = card({ near: false });
    expect(far.calls).toEqual(["unwant src/a.py"]);

    far.rerender({ near: true });
    expect(far.calls).toContain("want src/a.py");
  });

  test("a binary file is never fetched and says so", () => {
    const binary = card({ file: changed("logo.png", { binary: true, added: 0, deleted: 0 }), near: true });

    expect(binary.calls).not.toContain("want logo.png");
    expect(screen.getByText("Binary file not shown.")).toBeTruthy();
  });

  test("a collapsed card gives up its diff", () => {
    const shown = card({ near: true });
    fireEvent.click(screen.getByRole("button", { name: "Collapse src/a.py" }));

    expect(shown.calls.at(-1)).toBe("unwant src/a.py");
  });

  test("the header says what kind of change it is and how many lines", () => {
    card({ file: changed("new.py", { status: "A", added: 12, deleted: 0 }) });

    expect(screen.getByText("New file")).toBeTruthy();
    expect(screen.getByText("+12")).toBeTruthy();
    expect(screen.getByText("-0")).toBeTruthy();
  });

  test("ticking Acknowledge reports it and collapses the card", () => {
    const { props } = card();
    fireEvent.click(screen.getByLabelText("Acknowledge"));

    expect(props.onViewed).toHaveBeenCalledWith(props.file, true);
    expect(screen.getByRole("button", { name: "Expand src/a.py" })).toBeTruthy();
  });

  test("a viewed card starts collapsed", () => {
    card({ viewed: true });

    expect(screen.getByRole("button", { name: "Expand src/a.py" })).toBeTruthy();
  });
});

const VIEWED_AT = "1234567".padEnd(40, "0");
const HEAD = "abcdef0".padEnd(40, "0");
const changedSince = (over: Partial<ReviewSinceViewed> = {}): ReviewSinceViewed => ({
  path: "src/a.py",
  viewed_commit: VIEWED_AT,
  acknowledged_commit: VIEWED_AT,
  state: "changed",
  commits: 3,
  file: changed("src/a.py", { added: 2, deleted: 5, blob: "c:d" }),
  ...over,
});

describe("ReviewFileCard diff since viewed", () => {
  const revisions = { repo: 1, base: "b", head: HEAD };

  test("a file with no viewed revision says it is against the base", () => {
    card();

    expect(screen.getByText("vs base")).toBeTruthy();
    expect(screen.queryByRole("status")).toBeNull();
  });

  test("in since mode a file changed since viewed shows that diff: its counts, its revision and the way back", () => {
    const shown = card({ since: changedSince(), mode: "since", revisions, near: true });

    expect(screen.getByText("vs acknowledged 1234567")).toBeTruthy();
    expect(screen.getByText("+2")).toBeTruthy();
    expect(screen.getByText("-5")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("Changed since acknowledged · 1234567..abcdef0 (3 commits)");
    expect(shown.calls).toContain(`want src/a.py\0since\0${VIEWED_AT}`);
    fireEvent.click(screen.getByRole("button", { name: "Show branch diff" }));
    expect(shown.props.onFlip).toHaveBeenCalledWith("src/a.py");
  });

  test("in branch mode the card still says it changed since viewed and offers the diff since", () => {
    const shown = card({ since: changedSince({ commits: 1 }), mode: "branch", revisions, near: true });

    expect(screen.getByText("vs base")).toBeTruthy();
    expect(screen.getByText("+3")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("(1 commit)");
    expect(shown.calls).toContain("want src/a.py");
    fireEvent.click(screen.getByRole("button", { name: "Show diff since acknowledged" }));
    expect(shown.props.onFlip).toHaveBeenCalledWith("src/a.py");
  });

  test("flipping a file in since mode shows its base diff", () => {
    card({ since: changedSince(), mode: "since", flipped: true, revisions });

    expect(screen.getByText("vs base")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Show diff since acknowledged" })).toBeTruthy();
  });

  test("a viewed revision that left the branch says so and shows the base diff", () => {
    card({ since: changedSince({ state: "gone", file: null, commits: 0 }), mode: "since", revisions });

    expect(screen.getByText("vs base")).toBeTruthy();
    expect(screen.getByRole("status").textContent).toContain("Acknowledged revision no longer on the branch");
    expect(screen.queryByRole("button", { name: /diff/ })).toBeNull();
  });

  test("switching to the other diff lets go of the one shown before", () => {
    const shown = card({ since: changedSince(), mode: "since", revisions, near: true });
    shown.rerender({ flipped: true });

    expect(shown.calls).toContain(`unwant src/a.py\0since\0${VIEWED_AT}`);
    expect(shown.calls.at(-1)).toBe("want src/a.py");
  });
});

describe("ReviewFileTree", () => {
  const files = [changed("docs/a.md"), changed("src/x/b.py"), changed("src/x/c.py", { status: "A" }), changed("README.md")];

  test("nests the files, folds a lone directory and marks the active and viewed ones", () => {
    const opened: string[] = [];
    render(
      <ReviewFileTree
        files={files}
        active="src/x/b.py"
        viewedPaths={new Set(["docs/a.md"])}
        verdicts={new Map()}
        onOpen={(path) => opened.push(path)}
      />,
    );

    expect(screen.getByText("src/x")).toBeTruthy();
    expect(document.querySelector('[aria-current="true"]')?.textContent).toContain("b.py");
    expect(screen.getByTitle("Acknowledged")).toBeTruthy();
    fireEvent.click(screen.getByText("c.py"));
    expect(opened).toEqual(["src/x/c.py"]);
  });

  test("the header totals the files, and the toggle collapses every folder", () => {
    render(<ReviewFileTree files={files} active={null} viewedPaths={new Set()} verdicts={new Map()} onOpen={() => undefined} />);

    expect(screen.getByText("+12")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Collapse all folders" }));
    expect(screen.queryByText("b.py")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Expand all folders" }));
    expect(screen.getByText("b.py")).toBeTruthy();
  });
  test("a comment on the file as a whole is written in a box under the header and listed on the card", async () => {
    const add = vi.fn(() => Promise.resolve());
    const first = card({ actions: { add, sendAgain: vi.fn(), remove: vi.fn() } });

    fireEvent.click(screen.getByRole("button", { name: "Comment on file" }));
    fireEvent.change(screen.getByPlaceholderText("Comment on src/a.py"), { target: { value: "Split this file" } });
    fireEvent.click(screen.getByRole("button", { name: "Comment" }));

    expect(add).toHaveBeenCalledWith({
      path: "src/a.py",
      old_path: null,
      side: "file",
      start_line: 0,
      end_line: 0,
      body: "Split this file",
    });
    first.rerender({
      comments: [{ id: 1, path: "src/a.py", old_path: null, side: "file", start_line: 0, end_line: 0, body: "Split this file", state: "sending", reply: null, error: null, run_id: null, outdated: false }],
    });
    expect(await screen.findByText("Split this file")).toBeInTheDocument();
  });
});
