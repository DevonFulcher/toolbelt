import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, test, vi } from "vitest";
import type { SlackAccepted, SlackChannel, SlackDraft, SlackDraftGroup, SlackDraftPr } from "../api/generated";
import { SlackDialog } from "./SlackDialog";

afterEach(() => {
  vi.unstubAllGlobals();
});

const DTEST: SlackChannel = { id: "DTEST", name: null };
const DOTHER: SlackChannel = { id: "DOTHER", name: "team-other" };

const draftPr = (number: number, title: string, over: Partial<SlackDraftPr> = {}): SlackDraftPr => ({
  repo: "o/r",
  number,
  url: `https://github.com/o/r/pull/${number}`,
  title,
  additions: 20,
  deletions: 4,
  branch_id: `1:b${number}`,
  channel: "DTEST",
  assignee: { id: "UA", name: "alan" },
  included: true,
  pr: "open",
  ci: "success",
  review: "requested",
  open_comments: 0,
  has_conflicts: false,
  next: {
    label: "Post in Slack",
    who: "you",
    kind: "post_slack",
    would_be: null,
  },
  needs_publish: true,
  ...over,
});

const TEXT = "- [Bottom](https://github.com/o/r/pull/1) @alan `+20/-4`\n\nThanks for your time!";

const group = (over: Partial<SlackDraftGroup> = {}): SlackDraftGroup => ({
  channel: DTEST,
  text: TEXT,
  assignee: { id: "UA", name: "alan" },
  candidates: [
    { id: "UW", name: "will" },
    { id: "UA", name: "alan" },
  ],
  prs: [draftPr(1, "Bottom")],
  ...over,
});

const draft = (over: Partial<SlackDraft> = {}, inGroup: Partial<SlackDraftGroup> = {}): SlackDraft => ({
  kind: "post",
  groups: [group(inGroup)],
  channels: [DTEST],
  thread_ts: null,
  thread_link: null,
  ...over,
});

const TWO_TEXT = [
  "- [Bottom](https://github.com/o/r/pull/1) @alan `+20/-4`",
  "  - [Top](https://github.com/o/r/pull/12) @alan `+5/-1`",
  "",
  "Thanks for your time!",
].join("\n");

const two = (): SlackDraft =>
  draft(
    {},
    {
      text: TWO_TEXT,
      prs: [draftPr(1, "Bottom"), draftPr(12, "Top", { additions: 5, deletions: 1 })],
    },
  );

const accepted = (): SlackAccepted => ({ prs: [{ repo: "o/r", number: 1 }] });

/** A fetch that answers the draft and send endpoints; records what it was sent. `redrafts`
 * answer the drafts asked for after the first, in turn (the last one keeps answering). */
function serve(opts: {
  draft?: SlackDraft | { status: number; detail: string };
  redrafts?: SlackDraft[];
  send?: SlackAccepted | { status: number; detail: string };
  publish?: SlackAccepted | { status: number; detail: string };
}) {
  const calls: { path: string; body: unknown }[] = [];
  let drafts = 0;
  const answer = (value: unknown) => {
    const failure = value as { status?: number; detail?: string };
    if (failure.status !== undefined && failure.detail !== undefined) {
      return {
        ok: false,
        status: failure.status,
        json: async () => ({ detail: failure.detail }),
      };
    }
    return { ok: true, status: 200, json: async () => value };
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (path: string, init: RequestInit) => {
      const body = JSON.parse(String(init.body)) as unknown;
      calls.push({ path, body });
      if (path === "/api/slack/draft") {
        const index = drafts++;
        const later = opts.redrafts;
        if (index > 0 && later !== undefined) return answer(later[Math.min(index - 1, later.length - 1)]);
        return answer(opts.draft ?? draft());
      }
      if (path === "/api/slack/publish") return answer(opts.publish ?? accepted());
      return answer(opts.send ?? accepted());
    }),
  );
  return calls;
}

const open = async (onClose: () => void = () => undefined) => {
  render(<SlackDialog id="1:a" onClose={onClose} />);
  return screen.findByRole("textbox");
};

/** Opens a dialog whose draft has several messages. */
const openAll = async (onClose: () => void = () => undefined) => {
  render(<SlackDialog id="1:a" onClose={onClose} />);
  return screen.findAllByRole("textbox");
};

/** The request body of the `n`th call, as the dialog sent it. */
const bodyOf = (calls: { body: unknown }[], n: number) => calls[n].body as Record<string, unknown>;

describe("the Post in Slack dialog", () => {
  test("shows the message, where it goes and who is asked, and sends nothing yet", async () => {
    const calls = serve({});

    const box = await open();

    expect(box).toHaveValue(TEXT);
    expect(screen.getByRole("dialog", { name: "Post in Slack" })).toBeInTheDocument();
    expect(screen.getAllByText("DTEST").length).toBeGreaterThan(0);
    expect(screen.getAllByRole("link", { name: "o/r#1" })[0]).toHaveAttribute("href", "https://github.com/o/r/pull/1");
    expect(screen.getByLabelText("Ask about o/r#1")).toHaveValue("UA");
    expect(screen.getByLabelText("Ask everyone in DTEST")).toHaveValue("UA");
    expect(calls).toEqual([{ path: "/api/slack/draft", body: { id: "1:a", assignee_id: null } }]);
  });

  test("asking someone else renames them in the text and keeps what was edited", async () => {
    serve({});
    const box = await open();
    fireEvent.change(box, {
      target: { value: `${TEXT}\nPlease look today @alan.` },
    });

    fireEvent.change(screen.getByLabelText("Ask everyone in DTEST"), {
      target: { value: "UW" },
    });

    expect(box).toHaveValue(TEXT.replace("@alan", "@will") + "\nPlease look today @will.");
  });

  test("Post sends the edited text, who was asked and the PRs, then closes: it posts in the background", async () => {
    const calls = serve({});
    const onClose = vi.fn();
    const box = await open(onClose);
    fireEvent.change(box, {
      target: { value: "edited https://github.com/o/r/pull/1 @alan" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Post" }));

    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(calls[1]).toEqual({
      path: "/api/slack/send",
      body: {
        id: "1:a",
        kind: "post",
        thread_ts: null,
        groups: [
          {
            channel: "DTEST",
            text: "edited https://github.com/o/r/pull/1 @alan",
            assignee_id: "UA",
            prs: [{ repo: "o/r", number: 1, assignee_id: "UA" }],
          },
        ],
      },
    });
  });

  test("while the server takes the message the button says it is sending", async () => {
    let release: () => void = () => undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (path: string) => {
        if (path === "/api/slack/draft") return { ok: true, status: 200, json: async () => draft() };
        await new Promise<void>((resolve) => (release = resolve));
        return { ok: true, status: 202, json: async () => accepted() };
      }),
    );
    await open();

    fireEvent.click(screen.getByRole("button", { name: "Post" }));

    expect(await screen.findByRole("button", { name: "Sending…" })).toBeDisabled();
    release();
  });

  test("a failed send says why and can be tried again", async () => {
    serve({ send: { status: 502, detail: "the Slack session timed out" } });
    await open();

    fireEvent.click(screen.getByRole("button", { name: "Post" }));

    expect(await screen.findByRole("alert")).toHaveTextContent("the Slack session timed out");
    expect(screen.getByRole("button", { name: "Post" })).toBeEnabled();
  });

  test("an empty message cannot be sent", async () => {
    serve({});
    const box = await open();

    fireEvent.change(box, { target: { value: "  " } });

    expect(screen.getByRole("button", { name: "Post" })).toBeDisabled();
  });

  test("when there is nothing to post the dialog says why", async () => {
    serve({
      draft: {
        status: 409,
        detail: "Nothing to post or bump: the branch's next action is not about Slack.",
      },
    });
    render(<SlackDialog id="1:a" onClose={() => undefined} />);

    expect(await screen.findByRole("alert")).toHaveTextContent("Nothing to post or bump");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
  });

  describe("a post of several PRs", () => {
    test("each PR has its own picker, and the one above them asks everyone", async () => {
      serve({ draft: two() });
      await open();

      expect(screen.getByLabelText("Ask about o/r#1")).toHaveValue("UA");
      expect(screen.getByLabelText("Ask about o/r#12")).toHaveValue("UA");
      expect(screen.getByLabelText("Ask everyone in DTEST")).toHaveValue("UA");
    });

    test("asking someone else about one PR changes only its line", async () => {
      serve({ draft: two() });
      const box = await open();

      fireEvent.change(screen.getByLabelText("Ask about o/r#12"), {
        target: { value: "UW" },
      });

      const lines = (box as HTMLTextAreaElement).value.split("\n");
      expect(lines[0]).toContain("@alan");
      expect(lines[1]).toContain("@will");
      expect(screen.getByLabelText("Ask everyone in DTEST")).toHaveValue(""); // different people now
    });

    test("asking everyone changes every line and every picker", async () => {
      serve({ draft: two() });
      const box = await open();
      fireEvent.change(screen.getByLabelText("Ask about o/r#12"), {
        target: { value: "UW" },
      });

      fireEvent.change(screen.getByLabelText("Ask everyone in DTEST"), {
        target: { value: "UW" },
      });

      expect((box as HTMLTextAreaElement).value).not.toContain("@alan");
      expect(screen.getByLabelText("Ask about o/r#1")).toHaveValue("UW");
      expect(screen.getByLabelText("Ask about o/r#12")).toHaveValue("UW");
    });

    test("sends each PR with the person asked about it", async () => {
      const calls = serve({ draft: two(), send: { prs: [] } });
      await open();
      fireEvent.change(screen.getByLabelText("Ask about o/r#12"), {
        target: { value: "UW" },
      });

      fireEvent.click(screen.getByRole("button", { name: "Post" }));

      await waitFor(() => expect(calls).toHaveLength(2));
      expect((bodyOf(calls, 1).groups as { prs: unknown }[])[0].prs).toEqual([
        { repo: "o/r", number: 1, assignee_id: "UA" },
        { repo: "o/r", number: 12, assignee_id: "UW" },
      ]);
    });
  });

  describe("which PRs the message covers", () => {
    const heldPr = () =>
      draftPr(1, "Bottom", {
        included: false,
        ci: "failed",
        open_comments: 2,
        has_conflicts: true,
        needs_publish: false,
        next: {
          label: "With an agent",
          who: "agent",
          kind: "claimed",
          would_be: { label: "Post in Slack", who: "you", kind: "post_slack" },
        },
      });
    const held = (): SlackDraft =>
      draft(
        {},
        {
          text: "- [Top](https://github.com/o/r/pull/12) @alan `+5/-1`\n\nThanks for your time!",
          prs: [heldPr(), draftPr(12, "Top", { additions: 5, deletions: 1 })],
        },
      );

    test("a PR an agent holds starts unchecked and says why, beside what else is known of each PR", async () => {
      serve({ draft: held() });
      await open();

      expect(screen.getByRole("checkbox", { name: "Include o/r#1" })).not.toBeChecked();
      expect(screen.getByRole("checkbox", { name: "Include o/r#12" })).toBeChecked();
      const list = screen.getByRole("list", { name: "PRs for DTEST" });
      expect(within(list).getByText(/CI failed/)).toHaveTextContent(
        "+20/-4 · CI failed · review requested · 2 open comments · merge conflicts · With an agent (would be: Post in Slack)",
      );
      expect(within(list).getByText(/\+5\/-1/)).toHaveTextContent("+5/-1 · CI success · review requested");
    });

    test("checking it asks the server for the messages of the PRs now checked, with who is asked about each", async () => {
      const calls = serve({ draft: held() });
      await open();
      fireEvent.change(screen.getByLabelText("Ask about o/r#12"), {
        target: { value: "UW" },
      });

      fireEvent.click(screen.getByRole("checkbox", { name: "Include o/r#1" }));

      await waitFor(() => expect(calls).toHaveLength(2));
      expect(calls[1]).toEqual({
        path: "/api/slack/draft",
        body: {
          id: "1:a",
          assignee_id: null,
          selection: [
            {
              repo: "o/r",
              number: 1,
              included: true,
              channel: "DTEST",
              assignee_id: "UA",
            },
            {
              repo: "o/r",
              number: 12,
              included: true,
              channel: "DTEST",
              assignee_id: "UW",
            },
          ],
        },
      });
    });

    test("the message becomes what the server wrote for the PRs checked", async () => {
      serve({ draft: held(), redrafts: [two()] });
      const box = await open();

      fireEvent.click(screen.getByRole("checkbox", { name: "Include o/r#1" }));

      await waitFor(() => expect(box).toHaveValue(TWO_TEXT));
      expect(screen.getByRole("checkbox", { name: "Include o/r#1" })).toBeChecked();
    });

    test("unchecking a PR is sent as a request for the others and Post sends only those", async () => {
      const onlyTop = draft(
        {},
        {
          text: "- [Top](https://github.com/o/r/pull/12) @alan `+5/-1`",
          prs: [draftPr(1, "Bottom", { included: false }), draftPr(12, "Top", { additions: 5, deletions: 1 })],
        },
      );
      const calls = serve({
        draft: two(),
        redrafts: [onlyTop],
        send: { prs: [] },
      });
      await open();

      fireEvent.click(screen.getByRole("checkbox", { name: "Include o/r#1" }));
      await waitFor(() => expect(calls).toHaveLength(2));
      expect((bodyOf(calls, 1).selection as { included: boolean }[]).map((pick) => pick.included)).toEqual([
        false,
        true,
      ]);
      await waitFor(() => expect(screen.getByRole("button", { name: "Post" })).toBeEnabled());
      fireEvent.click(screen.getByRole("button", { name: "Post" }));

      await waitFor(() => expect(calls).toHaveLength(3));
      expect((bodyOf(calls, 2).groups as { prs: unknown }[])[0].prs).toEqual([
        { repo: "o/r", number: 12, assignee_id: "UA" },
      ]);
    });

    test("with nothing checked there is nothing to post", async () => {
      const calls = serve({ draft: held() });
      await open();

      fireEvent.click(screen.getByRole("checkbox", { name: "Include o/r#12" }));

      await waitFor(() => expect(screen.queryByRole("textbox")).toBeNull());
      expect(screen.getByRole("button", { name: "Post" })).toBeDisabled();
      expect(calls).toHaveLength(1); // no request for a message about no PR
    });

    test("a refused rewrite says why and puts the checkbox back", async () => {
      serve({ draft: held(), redrafts: [] });
      let drafts = 0;
      vi.stubGlobal(
        "fetch",
        vi.fn(async () =>
          drafts++ === 0
            ? { ok: true, status: 200, json: async () => held() }
            : {
                ok: false,
                status: 409,
                json: async () => ({ detail: "Pick at least one PR to post." }),
              },
        ),
      );
      await open();

      fireEvent.click(screen.getByRole("checkbox", { name: "Include o/r#1" }));

      expect(await screen.findByRole("alert")).toHaveTextContent("Pick at least one PR");
      expect(screen.getByRole("checkbox", { name: "Include o/r#1" })).not.toBeChecked();
    });

    test("a single PR shows what is known of it", async () => {
      serve({});
      await open();

      expect(screen.getByRole("checkbox", { name: "Include o/r#1" })).toBeChecked();
      expect(screen.getByText(/CI success/)).toHaveTextContent("+20/-4 · CI success · review requested");
    });
  });

  describe("PRs of several channels", () => {
    const other = (over: Partial<SlackDraftPr> = {}) =>
      draftPr(7, "Elsewhere", {
        repo: "o/other",
        channel: "DOTHER",
        assignee: { id: "UN", name: "ana" },
        included: false,
        ...over,
      });
    const elsewhere = (text = "", prs = [other()]): SlackDraftGroup => ({
      channel: DOTHER,
      text,
      assignee: text ? { id: "UN", name: "ana" } : null,
      candidates: [{ id: "UN", name: "ana" }],
      prs,
    });
    const both = (): SlackDraft => ({
      ...draft(),
      groups: [group(), elsewhere()],
      channels: [DTEST, DOTHER],
    });

    test("a section per channel lists its PRs, with the name of the channel beside its ID", async () => {
      serve({ draft: both() });
      await openAll();

      const mine = screen.getByRole("region", { name: "Message for DTEST" });
      const theirs = screen.getByRole("region", {
        name: "Message for team-other (DOTHER)",
      });
      expect(within(mine).getByRole("checkbox", { name: "Include o/r#1" })).toBeChecked();
      expect(within(theirs).getByRole("checkbox", { name: "Include o/other#7" })).not.toBeChecked();
      expect(within(theirs).getByRole("heading", { name: /team-other/ })).toBeInTheDocument();
      expect(within(theirs).getByText("DOTHER")).toBeInTheDocument();
      // nothing in the channel is checked: no message to write there
      expect(within(theirs).queryByRole("textbox")).toBeNull();
      expect(within(theirs).getByText(/no PR of it is checked/)).toBeInTheDocument();
      expect(screen.getByLabelText("Channel for o/r#1")).toHaveValue("DTEST");
      expect(screen.getByLabelText("Channel for o/other#7")).toHaveValue("DOTHER");
    });

    test("with one channel the picker still offers a direct message to the reviewer asked about the PR", async () => {
      serve({});
      await open();

      const picker = screen.getByLabelText("Channel for o/r#1");
      expect(picker).toHaveValue("DTEST");
      expect(
        within(picker)
          .getAllByRole("option")
          .map((option) => option.textContent),
      ).toEqual(["DTEST", "Direct message"]);
    });

    describe("a direct message to the reviewer", () => {
      const dmGroup = (): SlackDraftGroup => ({
        channel: { id: "dm:UA", name: "DM to alan" },
        text: "[Bottom](https://github.com/o/r/pull/1) `+20/-4`\n\nThanks for your time!",
        assignee: { id: "UA", name: "alan" },
        candidates: [
          { id: "UW", name: "will" },
          { id: "UA", name: "alan" },
        ],
        prs: [draftPr(1, "Bottom", { channel: "dm:UA" })],
      });

      test("choosing it moves the PR to the DM of its reviewer and asks the server again", async () => {
        const calls = serve({ redrafts: [{ ...draft(), groups: [dmGroup()] }] });
        await open();

        fireEvent.change(screen.getByLabelText("Channel for o/r#1"), { target: { value: "dm" } });

        await waitFor(() => expect(screen.getByRole("region", { name: "Message for DM to alan" })).toBeInTheDocument());
        expect(bodyOf(calls, 1).selection).toEqual([
          { repo: "o/r", number: 1, included: true, channel: "dm:UA", assignee_id: "UA" },
        ]);
        const section = screen.getByRole("region", { name: "Message for DM to alan" });
        expect(within(section).getByRole("heading")).toHaveTextContent("DM to alan");
        expect(within(section).queryByText("dm:UA")).toBeNull();
        expect(screen.getByLabelText("Channel for o/r#1")).toHaveValue("dm");
        // the recipient is fixed: there is no Ask-everyone picker to disagree with it
        expect(screen.queryByLabelText(/Ask everyone/)).toBeNull();
      });

      test("asking someone else about a PR in a DM moves it to that person's DM", async () => {
        const calls = serve({ draft: { ...draft(), groups: [dmGroup()] }, redrafts: [draft()] });
        await open();

        fireEvent.change(screen.getByLabelText("Ask about o/r#1"), { target: { value: "UW" } });

        await waitFor(() => expect(calls).toHaveLength(2));
        expect(bodyOf(calls, 1).selection).toEqual([
          { repo: "o/r", number: 1, included: true, channel: "dm:UW", assignee_id: "UW" },
        ]);
      });

      test("Post sends the DM as a message to the dm destination", async () => {
        const calls = serve({ draft: { ...draft(), groups: [dmGroup()] } });
        await open();

        fireEvent.click(screen.getByRole("button", { name: "Post" }));

        await waitFor(() => expect(calls).toHaveLength(2));
        expect(bodyOf(calls, 1).groups).toEqual([
          {
            channel: "dm:UA",
            text: dmGroup().text,
            assignee_id: "UA",
            prs: [{ repo: "o/r", number: 1, assignee_id: "UA" }],
          },
        ]);
      });

      test("a PR with nobody asked cannot be moved to a DM", async () => {
        serve({ draft: draft({}, { prs: [draftPr(1, "Bottom", { assignee: null })] }) });
        await open();

        const option = within(screen.getByLabelText("Channel for o/r#1")).getByRole("option", {
          name: "Direct message",
        });

        expect(option).toBeDisabled();
      });
    });

    test("moving a PR to another channel asks the server again and shows it there with that channel's reviewers", async () => {
      const moved: SlackDraft = {
        ...draft(),
        groups: [
          elsewhere("- [Bottom](https://github.com/o/r/pull/1) @ana `+20/-4`", [
            draftPr(1, "Bottom", { channel: "DOTHER", assignee: { id: "UN", name: "ana" } }),
          ]),
        ],
        channels: [DTEST, DOTHER],
      };
      const calls = serve({
        draft: { ...both(), groups: [group(), elsewhere()] },
        redrafts: [moved],
      });
      await openAll();

      fireEvent.change(screen.getByLabelText("Channel for o/r#1"), {
        target: { value: "DOTHER" },
      });

      await waitFor(() => expect(screen.getByRole("textbox")).toHaveValue(moved.groups[0].text));
      expect(bodyOf(calls, 1).selection).toEqual([
        {
          repo: "o/r",
          number: 1,
          included: true,
          channel: "DOTHER",
          assignee_id: "UA",
        },
        {
          repo: "o/other",
          number: 7,
          included: false,
          channel: "DOTHER",
          assignee_id: "UN",
        },
      ]);
      const theirs = screen.getByRole("region", {
        name: "Message for team-other (DOTHER)",
      });
      expect(within(theirs).getByLabelText("Ask about o/r#1")).toHaveValue("UN");
      expect(within(theirs).getByLabelText("Ask about o/r#1")).toHaveTextContent("ana");
    });

    test("a message nothing changed for keeps what was edited when another channel's PRs change", async () => {
      const both2: SlackDraft = {
        ...draft(),
        groups: [
          group(),
          elsewhere("- [Elsewhere](https://github.com/o/other/pull/7) @ana", [other({ included: true })]),
        ],
        channels: [DTEST, DOTHER],
      };
      const then: SlackDraft = {
        ...both2,
        groups: [
          group({
            text: "",
            assignee: null,
            prs: [draftPr(1, "Bottom", { included: false })],
          }),
          both2.groups[1],
        ],
      };
      serve({ draft: both2, redrafts: [then] });
      await openAll();
      const theirText = screen.getByLabelText("Message text for team-other (DOTHER)");
      fireEvent.change(theirText, {
        target: { value: "edited for the other channel @ana" },
      });

      fireEvent.click(screen.getByRole("checkbox", { name: "Include o/r#1" }));

      await waitFor(() => expect(screen.queryByLabelText("Message text for DTEST")).toBeNull());
      expect(screen.getByLabelText("Message text for team-other (DOTHER)")).toHaveValue(
        "edited for the other channel @ana",
      );
    });

    test("Post sends one message per channel with its own text and PRs", async () => {
      const both2: SlackDraft = {
        ...draft(),
        groups: [
          group(),
          elsewhere("- [Elsewhere](https://github.com/o/other/pull/7) @ana", [other({ included: true })]),
        ],
        channels: [DTEST, DOTHER],
      };
      const calls = serve({ draft: both2 });
      const onClose = vi.fn();
      await openAll(onClose);

      fireEvent.click(screen.getByRole("button", { name: "Post" }));

      await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
      expect(bodyOf(calls, 1).groups).toEqual([
        {
          channel: "DTEST",
          text: TEXT,
          assignee_id: "UA",
          prs: [{ repo: "o/r", number: 1, assignee_id: "UA" }],
        },
        {
          channel: "DOTHER",
          text: "- [Elsewhere](https://github.com/o/other/pull/7) @ana",
          assignee_id: "UN",
          prs: [{ repo: "o/other", number: 7, assignee_id: "UN" }],
        },
      ]);
    });

    test("one empty message keeps Post from being sent", async () => {
      const both2: SlackDraft = {
        ...draft(),
        groups: [
          group(),
          elsewhere("- [Elsewhere](https://github.com/o/other/pull/7) @ana", [other({ included: true })]),
        ],
        channels: [DTEST, DOTHER],
      };
      serve({ draft: both2 });
      await openAll();

      fireEvent.change(screen.getByLabelText("Message text for team-other (DOTHER)"), { target: { value: "" } });

      expect(screen.getByRole("button", { name: "Post" })).toBeDisabled();
    });
  });

  test("a bump links to the original post in Slack", async () => {
    serve({
      draft: draft(
        {
          kind: "bump",
          thread_ts: "1792500000.000100",
          thread_link: "https://s.slack.com/archives/DTEST/p1792500000000100",
        },
        { text: "It has been over 24 hours" },
      ),
    });
    render(<SlackDialog id="1:a" onClose={() => undefined} />);

    const link = await screen.findByRole("link", {
      name: "Original post in Slack",
    });

    expect(link).toHaveAttribute("href", "https://s.slack.com/archives/DTEST/p1792500000000100");
  });

  test("a post has no original post to link to", async () => {
    serve({ draft: draft() });
    render(<SlackDialog id="1:a" onClose={() => undefined} />);
    await screen.findByRole("button", { name: "Post" });

    expect(screen.queryByRole("link", { name: "Original post in Slack" })).toBeNull();
  });

  test("a bump says it replies in a thread and sends that thread", async () => {
    const calls = serve({
      draft: draft({ kind: "bump", thread_ts: "1792500000.000100" }, { text: "It has been over 24 hours" }),
    });
    render(<SlackDialog id="1:a" onClose={() => undefined} />);
    await screen.findByRole("textbox");

    expect(screen.getByRole("dialog", { name: "Bump in Slack" })).toBeInTheDocument();
    expect(screen.getByText(/Replies in a thread of/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Send bump" }));

    await waitFor(() => expect(calls).toHaveLength(2));
    expect(calls[1].body).toMatchObject({
      kind: "bump",
      thread_ts: "1792500000.000100",
    });
  });

  describe("reassigning a posted PR", () => {
    const reassignDraft = (): SlackDraft =>
      draft(
        {
          kind: "reassign",
          thread_ts: "1792500000.000100",
          thread_link: "https://s.slack.com/archives/DTEST/p1792500000000100",
        },
        {
          text: "@alan, would you mind if I reassign [r#1](https://github.com/o/r/pull/1) to you? Thanks!",
        },
      );

    test("asks the server for a reassignment and says it replies in the thread", async () => {
      const calls = serve({ draft: reassignDraft() });
      render(<SlackDialog id="1:a" reassign onClose={() => undefined} />);
      await screen.findByRole("textbox");

      expect(calls[0]).toEqual({
        path: "/api/slack/draft",
        body: { id: "1:a", assignee_id: null, reassign: true },
      });
      expect(screen.getByRole("dialog", { name: "Reassign in Slack" })).toBeInTheDocument();
      expect(screen.getByText(/Replies in a thread of/)).toBeInTheDocument();
      expect(screen.getByRole("link", { name: "Original post in Slack" })).toBeInTheDocument();
    });

    test("asking someone else renames the new reviewer in the text", async () => {
      serve({ draft: reassignDraft() });
      render(<SlackDialog id="1:a" reassign onClose={() => undefined} />);
      const box = await screen.findByRole("textbox");

      fireEvent.change(screen.getByRole("combobox"), {
        target: { value: "UW" },
      });

      expect(box).toHaveValue(reassignDraft().groups[0].text.replaceAll("@alan", "@will"));
    });

    test("Send reassignment sends it as a reassignment in that thread", async () => {
      const calls = serve({ draft: reassignDraft() });
      const onClose = vi.fn();
      render(<SlackDialog id="1:a" reassign onClose={onClose} />);
      await screen.findByRole("textbox");

      fireEvent.click(screen.getByRole("button", { name: "Send reassignment" }));

      await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
      expect(calls[1].body).toMatchObject({
        kind: "reassign",
        thread_ts: "1792500000.000100",
        groups: [
          {
            channel: "DTEST",
            assignee_id: "UA",
            prs: [{ repo: "o/r", number: 1, assignee_id: "UA" }],
          },
        ],
      });
    });
  });

  test("Close closes it", async () => {
    serve({});
    const onClose = vi.fn();
    render(<SlackDialog id="1:a" onClose={onClose} />);
    await screen.findByRole("textbox");

    fireEvent.click(within(screen.getByRole("dialog")).getByRole("button", { name: "Close" }));

    expect(onClose).toHaveBeenCalled();
  });
});

describe("the Publish PR dialog", () => {
  const openPublish = async (onClose: () => void = () => undefined) => {
    render(<SlackDialog id="1:b1" onClose={onClose} publish />);
    return screen.findByRole("textbox");
  };

  test("compresses the ready PR and posts only after confirmation", async () => {
    const calls = serve({});
    const onClose = vi.fn();

    const box = await openPublish(onClose);

    expect(screen.getByRole("dialog", { name: "Publish PR and post in Slack" })).toBeInTheDocument();
    expect(screen.getByText("The PR will be compressed before this message is posted.")).toBeInTheDocument();
    expect(
      screen.getByText("For a supported PR, GitHub Copilot will also watch for failed Actions and merge conflicts."),
    ).toBeInTheDocument();
    expect(calls).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Publish PR and post in Slack" }));

    await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
    expect(calls[1]).toEqual({
      path: "/api/slack/publish",
      body: {
        id: "1:b1",
        kind: "post",
        thread_ts: null,
        groups: [
          {
            channel: "DTEST",
            text: TEXT,
            assignee_id: "UA",
            prs: [{ repo: "o/r", number: 1, assignee_id: "UA" }],
          },
        ],
        post_in_slack: true,
      },
    });
    expect(box).toHaveValue(TEXT);
  });

  test("marks a draft ready before posting", async () => {
    serve({
      draft: draft({}, { prs: [draftPr(1, "Bottom", { pr: "draft" })] }),
    });
    await openPublish();

    expect(
      screen.getByText("The draft PR will be marked ready for review before this message is posted."),
    ).toBeInTheDocument();
  });

  test("says how many PRs and channels it publishes and posts", async () => {
    serve({
      draft: {
        ...two(),
        groups: [
          group({
            text: TWO_TEXT,
            prs: [draftPr(1, "Bottom"), draftPr(12, "Top", { additions: 5, deletions: 1 })],
          }),
          {
            channel: DOTHER,
            text: "- [Elsewhere](https://github.com/o/other/pull/7) @ana",
            assignee: { id: "UN", name: "ana" },
            candidates: [{ id: "UN", name: "ana" }],
            prs: [
              draftPr(7, "Elsewhere", {
                repo: "o/other",
                channel: "DOTHER",
                assignee: { id: "UN", name: "ana" },
              }),
            ],
          },
        ],
        channels: [DTEST, DOTHER],
      },
    });
    render(<SlackDialog id="1:b1" onClose={() => undefined} publish />);
    await screen.findAllByRole("textbox");

    expect(screen.getByRole("dialog", { name: "Publish PRs and post in Slack" })).toBeInTheDocument();
    expect(
      screen.getByText(
        "The checked PRs will be compressed, and drafts among them marked ready for review, before the messages are posted.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: "Publish 3 PRs and post in Slack (2 channels)",
      }),
    ).toBeEnabled();
  });

  test("shows publishing progress and keeps the dialog open when publish fails", async () => {
    let release: () => void = () => undefined;
    vi.stubGlobal(
      "fetch",
      vi.fn(async (path: string) => {
        if (path === "/api/slack/draft") return { ok: true, status: 200, json: async () => draft() };
        await new Promise<void>((resolve) => (release = resolve));
        return {
          ok: false,
          status: 409,
          json: async () => ({ detail: "The PR could not be published." }),
        };
      }),
    );
    await openPublish();

    fireEvent.click(screen.getByRole("button", { name: "Publish PR and post in Slack" }));

    expect(
      await screen.findByRole("button", {
        name: "Publishing PR and posting in Slack…",
      }),
    ).toBeDisabled();
    release();
    expect(await screen.findByRole("alert")).toHaveTextContent("The PR could not be published.");
    expect(screen.getByRole("button", { name: "Publish PR and post in Slack" })).toBeEnabled();
  });

  describe("without a Slack post", () => {
    test("has Post in Slack checked, and unchecking it hides the Slack fields and offers Publish PR", async () => {
      serve({});
      await openPublish();
      const toggle = screen.getByRole("checkbox", { name: "Post in Slack" });
      expect(toggle).toBeChecked();
      expect(screen.getByRole("dialog", { name: "Publish PR and post in Slack" })).toBeInTheDocument();

      fireEvent.click(toggle);

      expect(screen.getByRole("dialog", { name: "Publish PR" })).toBeInTheDocument();
      expect(screen.queryByRole("textbox")).toBeNull();
      expect(screen.queryByRole("combobox")).toBeNull();
      expect(screen.queryByText("DTEST")).toBeNull();
      expect(screen.queryByRole("button", { name: "Publish PR and post in Slack" })).toBeNull();
      expect(screen.getByRole("button", { name: "Publish PR" })).toBeEnabled();
      // Checking it again brings the message back, as it was.
      fireEvent.click(toggle);
      expect(screen.getByRole("textbox")).toHaveValue(TEXT);
    });

    test("publishes with only the id and the choice, says Publishing… while it is out, and closes", async () => {
      const calls = serve({});
      const onClose = vi.fn();
      await openPublish(onClose);
      fireEvent.click(screen.getByRole("checkbox", { name: "Post in Slack" }));

      fireEvent.click(screen.getByRole("button", { name: "Publish PR" }));

      expect(screen.getByRole("button", { name: "Publishing…" })).toBeDisabled();
      await waitFor(() => expect(onClose).toHaveBeenCalledOnce());
      expect(calls.at(-1)).toEqual({
        path: "/api/slack/publish",
        body: { id: "1:b1", post_in_slack: false },
      });
    });

    test("does not wait for the draft message: it can be published while the message is still being written", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(() => new Promise(() => undefined)),
      );
      render(<SlackDialog id="1:a" onClose={() => undefined} publish />);

      fireEvent.click(screen.getByRole("checkbox", { name: "Post in Slack" }));

      expect(screen.getByRole("button", { name: "Publish PR" })).toBeEnabled();
    });

    test("a refusal is shown and the button comes back", async () => {
      serve({
        publish: {
          status: 409,
          detail: "This PR is no longer ready to publish.",
        },
      });
      await openPublish();
      fireEvent.click(screen.getByRole("checkbox", { name: "Post in Slack" }));

      fireEvent.click(screen.getByRole("button", { name: "Publish PR" }));

      expect(await screen.findByRole("alert")).toHaveTextContent("no longer ready");
      expect(screen.getByRole("button", { name: "Publish PR" })).toBeEnabled();
    });
  });
});
