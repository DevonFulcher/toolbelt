// Lets the user review, edit and confirm the Slack messages for PRs. A post lists every
// PR that is ready (in any repo), checks the ones of the stack the dialog was opened from
// and shows one section per channel with its own message and reviewers: a PR can be moved
// to another channel, and PRs going to the same channel are one message. Drafts among them
// are published first. Opened from a card; nothing is sent until the user confirms.
import { useEffect, useState } from "react";
import { fetchSlackDraft, publishSlack, sendSlack } from "../api/client";
import type { SlackChannel, SlackDraft, SlackDraftGroup, SlackDraftPr, SlackSendRequest } from "../api/generated";
import { prInfo, renameMention } from "../logic/slackText";
import { Dialog } from "./Dialog";
import { StableSelect, type SelectOption } from "./StableSelect";

type Phase =
  | { name: "loading" }
  | { name: "failed"; text: string }
  | { name: "ready"; draft: SlackDraft }
  | { name: "rewriting"; draft: SlackDraft }
  | { name: "sending"; draft: SlackDraft };

/** What the user decided about one PR of the draft. */
interface Pick {
  included: boolean;
  channel: string;
  /** Who is asked about it (a Slack user ID). */
  assignee: string | null;
}
type Picks = Record<string, Pick>;

const TITLES: Record<SlackDraft["kind"], string> = {
  post: "Post in Slack",
  bump: "Bump in Slack",
  reassign: "Reassign in Slack",
};
const SEND_LABELS: Record<SlackDraft["kind"], string> = {
  post: "Post",
  bump: "Send bump",
  reassign: "Send reassignment",
};

const keyOf = (pr: { repo: string; number: number }): string => `${pr.repo}#${pr.number}`;
const prsOf = (draft: SlackDraft): SlackDraftPr[] => draft.groups.flatMap((group) => group.prs);
const picksOf = (draft: SlackDraft): Picks =>
  Object.fromEntries(
    prsOf(draft).map((pr) => [
      keyOf(pr),
      {
        included: pr.included,
        channel: pr.channel,
        assignee: pr.assignee?.id ?? null,
      },
    ]),
  );
const textsOf = (draft: SlackDraft): Record<string, string> =>
  Object.fromEntries(draft.groups.map((group) => [group.channel.id, group.text]));
/** Which PRs a group's message covers and who each asks: the message is kept when this is the same. */
const coverOf = (group: SlackDraftGroup, picks: Picks): string =>
  group.prs
    .filter((pr) => picks[keyOf(pr)]?.included)
    .map((pr) => `${keyOf(pr)}:${picks[keyOf(pr)].assignee}`)
    .join("|");

/** A destination that is a direct message to one reviewer: `dm:<Slack user ID>`. */
const DM_PREFIX = "dm:";
const DM_OPTION = "dm";
const isDm = (channel: string): boolean => channel.startsWith(DM_PREFIX);
const channelLabel = (channel: SlackChannel): string =>
  channel.name && !isDm(channel.id) ? `${channel.name} (${channel.id})` : (channel.name ?? channel.id);
const candidateOptions = (group: SlackDraftGroup): SelectOption[] =>
  group.candidates.map((person) => ({ value: person.id, label: person.name }));
const nameOf = (group: SlackDraftGroup, personId: string | null): string | undefined =>
  group.candidates.find((person) => person.id === personId)?.name;

export function SlackDialog({
  id,
  onClose,
  reassign = false,
  publish = false,
}: {
  id: string;
  onClose: () => void;
  /** Ask someone else to review the PR in the thread it was posted in, instead of the
   * post or bump the branch's next action calls for. */
  reassign?: boolean;
  /** Publish the checked PRs (compress them, mark a draft ready) before posting the
   * confirmed Slack messages. */
  publish?: boolean;
}) {
  const [phase, setPhase] = useState<Phase>({ name: "loading" });
  // What was decided about each PR of the draft, and the message of each channel (edited or not).
  const [picks, setPicks] = useState<Picks>({});
  const [texts, setTexts] = useState<Record<string, string>>({});
  const [problem, setProblem] = useState<string | null>(null);
  // Publishing only: whether to post in Slack too (not for a PR meant for people outside
  // the channel). Unchecked, the draft message is not needed and the dialog does not show it.
  const [postInSlack, setPostInSlack] = useState(true);
  const [publishingOnly, setPublishingOnly] = useState(false);
  const withoutPost = publish && !postInSlack;

  useEffect(() => {
    let current = true;
    fetchSlackDraft(id, { reassign })
      .then((draft) => {
        if (!current) return;
        setPicks(picksOf(draft));
        setTexts(textsOf(draft));
        setPhase({ name: "ready", draft });
      })
      .catch((error: unknown) => {
        if (current)
          setPhase({
            name: "failed",
            text: error instanceof Error ? error.message : String(error),
          });
      });
    return () => {
      current = false;
    };
  }, [id, reassign]);

  const draft = phase.name === "loading" || phase.name === "failed" ? null : phase.draft;
  const all = draft ? prsOf(draft) : [];
  const covered = all.filter((pr) => picks[keyOf(pr)]?.included);
  const toPublish = covered.filter((pr) => pr.needs_publish);
  const sections = draft ? draft.groups.filter((group) => group.prs.some((pr) => picks[keyOf(pr)]?.included)) : [];
  const several = covered.length > 1;
  const opener = all.find((pr) => pr.branch_id === id);
  const title = publish
    ? postInSlack
      ? `Publish ${several ? "PRs" : "PR"} and post in Slack`
      : "Publish PR"
    : draft
      ? TITLES[draft.kind]
      : "Slack";

  // Checking or unchecking a PR, or moving it to another channel, writes the messages
  // again (by the server, so the stack's indentation, the reviewers of the channel and the
  // assignee rules follow). A channel's message that is about the same PRs and people as
  // before keeps what was edited in it; the others are replaced.
  const redraft = (next: Picks): void => {
    if (phase.name !== "ready") return;
    const { draft: current } = phase;
    setProblem(null);
    if (!Object.values(next).some((pick) => pick.included)) {
      setPicks(next);
      return;
    }
    setPhase({ name: "rewriting", draft: current });
    fetchSlackDraft(id, {
      selection: prsOf(current).map((pr) => ({
        repo: pr.repo,
        number: pr.number,
        included: next[keyOf(pr)].included,
        channel: next[keyOf(pr)].channel,
        assignee_id: next[keyOf(pr)].assignee,
      })),
    })
      .then((rewritten) => {
        const decided = picksOf(rewritten);
        setTexts((before) => {
          const fresh = textsOf(rewritten);
          return Object.fromEntries(
            rewritten.groups.map((group) => {
              const was = current.groups.find((candidate) => candidate.channel.id === group.channel.id);
              const same =
                was !== undefined && coverOf(was, picks) === coverOf(group, decided) && coverOf(was, picks) !== "";
              return [group.channel.id, same ? (before[group.channel.id] ?? group.text) : fresh[group.channel.id]];
            }),
          );
        });
        setPicks(decided);
        setPhase({ name: "ready", draft: rewritten });
      })
      .catch((error: unknown) => {
        setProblem(error instanceof Error ? error.message : String(error));
        setPhase({ name: "ready", draft: current });
      });
  };

  const toggle = (pr: SlackDraftPr): void =>
    redraft({
      ...picks,
      [keyOf(pr)]: {
        ...picks[keyOf(pr)],
        included: !picks[keyOf(pr)].included,
      },
    });

  const moveTo = (pr: SlackDraftPr, channel: string, assignee?: string): void =>
    redraft({
      ...picks,
      [keyOf(pr)]: { ...picks[keyOf(pr)], channel, assignee: assignee ?? picks[keyOf(pr)].assignee },
    });

  // Asking someone else changes the name in the message, keeping any edits made to it.
  // Of several PRs in one message, asking about one changes only the lines linking that PR.
  const askAbout = (group: SlackDraftGroup, pr: SlackDraftPr, nextId: string): void => {
    const before = nameOf(group, picks[keyOf(pr)].assignee);
    const after = nameOf(group, nextId);
    const channel = group.channel.id;
    if (before && after) {
      setTexts((current) => ({
        ...current,
        [channel]: renameMention(
          current[channel],
          before,
          after,
          group.prs.filter((member) => picks[keyOf(member)].included).length > 1 ? pr.number : undefined,
        ),
      }));
    }
    setPicks((current) => ({
      ...current,
      [keyOf(pr)]: { ...current[keyOf(pr)], assignee: nextId },
    }));
  };

  // Asking everyone of a message (or the one person of a bump) changes every line.
  const askAll = (group: SlackDraftGroup, nextId: string): void => {
    const after = nameOf(group, nextId);
    const channel = group.channel.id;
    const members = group.prs.filter((pr) => picks[keyOf(pr)].included);
    if (after) {
      setTexts((current) => ({
        ...current,
        [channel]: members.reduce<string>((text, pr) => {
          const before = nameOf(group, picks[keyOf(pr)].assignee);
          if (!before) return text;
          return renameMention(text, before, after, members.length > 1 ? pr.number : undefined);
        }, current[channel]),
      }));
    }
    setPicks((current) => ({
      ...current,
      ...Object.fromEntries(members.map((pr) => [keyOf(pr), { ...current[keyOf(pr)], assignee: nextId }])),
    }));
  };

  const publishWithoutPost = (): void => {
    setProblem(null);
    setPublishingOnly(true);
    publishSlack({ id, post_in_slack: false })
      .then(onClose) // it publishes in the background: the card shows how it went
      .catch((error: unknown) => {
        setProblem(error instanceof Error ? error.message : String(error));
        setPublishingOnly(false);
      });
  };

  const send = (): void => {
    if (phase.name !== "ready") return;
    const { draft: ready } = phase;
    if (publish && ready.kind !== "post") {
      setProblem("Publishing a PR requires a new Slack post.");
      return;
    }
    setProblem(null);
    setPhase({ name: "sending", draft: ready });
    const request: SlackSendRequest = {
      id,
      kind: ready.kind,
      thread_ts: ready.thread_ts,
      groups: sections.map((group) => {
        const members = group.prs.filter((pr) => picks[keyOf(pr)].included);
        return {
          channel: group.channel.id,
          text: texts[group.channel.id] ?? "",
          assignee_id: picks[keyOf(members[0])].assignee,
          prs: members.map((pr) => ({
            repo: pr.repo,
            number: pr.number,
            assignee_id: picks[keyOf(pr)].assignee,
          })),
        };
      }),
    };
    (publish ? publishSlack({ ...request, kind: "post", post_in_slack: true }) : sendSlack(request))
      .then(onClose) // it posts in the background: the card shows how it went
      .catch((error: unknown) => {
        setProblem(error instanceof Error ? error.message : String(error));
        setPhase({ name: "ready", draft: ready });
      });
  };

  const busy = phase.name !== "ready";
  const publishNote = (): string => {
    if (several) {
      return "The checked PRs will be compressed, and drafts among them marked ready for review, before the messages are posted.";
    }
    return covered.some((pr) => pr.pr === "draft")
      ? "The draft PR will be marked ready for review before this message is posted."
      : "The PR will be compressed before this message is posted.";
  };

  return (
    <Dialog title={title} onClose={onClose}>
      {publish && (
        <label className="slack-field slack-post-toggle">
          <input
            type="checkbox"
            checked={postInSlack}
            disabled={publishingOnly || phase.name === "sending"}
            onChange={(event) => {
              setPostInSlack(event.target.checked);
              setProblem(null);
            }}
          />{" "}
          <span>Post in Slack</span>
        </label>
      )}
      {withoutPost && (
        <div className="slack-dialog">
          <p className="muted">
            {opener?.pr === "draft"
              ? "The draft PR will be marked ready for review. Nothing is posted in Slack."
              : "The PR will be compressed. Nothing is posted in Slack."}
          </p>
          <p className="muted">
            For a supported PR, GitHub Copilot will also watch for failed Actions and merge conflicts.
          </p>
          {problem && (
            <p className="error" role="alert">
              {problem}
            </p>
          )}
          <p>
            <button type="button" className="merge-button" disabled={publishingOnly} onClick={publishWithoutPost}>
              {publishingOnly ? "Publishing…" : "Publish PR"}
            </button>{" "}
            <span className="muted">Publishes the PR in the background. Its card will not ask for a Slack post.</span>
          </p>
        </div>
      )}
      {!withoutPost && phase.name === "loading" && <p className="muted">Writing the message…</p>}
      {!withoutPost && phase.name === "failed" && (
        <p className="error" role="alert">
          {phase.text}
        </p>
      )}
      {!withoutPost && draft && (
        <div className="slack-dialog">
          {publish && (
            <>
              <p className="muted">{publishNote()}</p>
              <p className="muted">
                For a supported PR, GitHub Copilot will also watch for failed Actions and merge conflicts.
              </p>
            </>
          )}
          {draft.kind === "post" ? (
            <p className="muted">
              Every PR that is ready is listed under the channel it goes to; each channel gets one message. Check the
              ones to post and move a PR to another channel if it belongs there.
            </p>
          ) : null}
          {draft.groups.map((group) => {
            const members = group.prs.filter((pr) => picks[keyOf(pr)]?.included);
            const channel = group.channel.id;
            const askedAbout = members.map((pr) => picks[keyOf(pr)].assignee);
            const same = askedAbout.every((who) => who === askedAbout[0]);
            const label = channelLabel(group.channel);
            const direct = isDm(channel);
            return (
              <section key={channel} className="slack-group" aria-label={`Message for ${label}`}>
                <h3 className="slack-group-title">
                  {group.channel.name ?? channel}
                  {group.channel.name && !direct && <code className="slack-channel-id">{channel}</code>}
                </h3>
                {draft.kind !== "post" && (
                  <p className="muted">
                    Replies in a thread of <code>{channel}</code> about{" "}
                    {group.prs.map((pr, index) => (
                      <span key={pr.url}>
                        {index > 0 && ", "}
                        <a href={pr.url} target="_blank" rel="noreferrer">{`${pr.repo}#${pr.number}`}</a>
                      </span>
                    ))}
                    .
                    {draft.thread_link && (
                      <>
                        {" "}
                        <a href={draft.thread_link} target="_blank" rel="noreferrer">
                          Original post in Slack
                        </a>
                      </>
                    )}
                  </p>
                )}
                {draft.kind === "post" ? (
                  <ul className="slack-per-pr" aria-label={`PRs for ${label}`}>
                    {group.prs.map((pr) => {
                      const pick = picks[keyOf(pr)];
                      return (
                        <li key={pr.url} className={pick?.included ? undefined : "slack-pr-left-out"}>
                          <div className="slack-pr-row">
                            <label>
                              <input
                                type="checkbox"
                                aria-label={`Include ${keyOf(pr)}`}
                                checked={pick?.included ?? false}
                                disabled={busy}
                                onChange={() => toggle(pr)}
                              />{" "}
                              <a
                                className="slack-pr-name"
                                href={pr.url}
                                target="_blank"
                                rel="noreferrer"
                                onClick={(event) => event.stopPropagation()}
                              >
                                {keyOf(pr)}
                              </a>{" "}
                              <span className="muted">{pr.title}</span>
                            </label>
                            <span className="slack-pr-controls">
                              <StableSelect
                                ariaLabel={`Channel for ${keyOf(pr)}`}
                                value={isDm(pick?.channel ?? channel) ? DM_OPTION : (pick?.channel ?? channel)}
                                disabled={busy}
                                onChange={(value) =>
                                  value === DM_OPTION ? moveTo(pr, `${DM_PREFIX}${pick?.assignee}`) : moveTo(pr, value)
                                }
                                options={[
                                  ...draft.channels.map((option) => ({
                                    value: option.id,
                                    label: option.name ?? option.id,
                                  })),
                                  // A message to the reviewer asked about the PR: needs one chosen.
                                  { value: DM_OPTION, label: "Direct message", disabled: pick?.assignee == null },
                                ]}
                              />
                              <StableSelect
                                ariaLabel={`Ask about ${keyOf(pr)}`}
                                value={pick?.assignee ?? ""}
                                disabled={busy || !pick?.included}
                                onChange={(value) =>
                                  // Asking someone else about a PR in a DM moves it to that person's DM.
                                  direct ? moveTo(pr, `${DM_PREFIX}${value}`, value) : askAbout(group, pr, value)
                                }
                                options={[
                                  ...(pick?.assignee == null ? [{ value: "", label: "nobody chosen" }] : []),
                                  ...candidateOptions(group),
                                ]}
                              />
                            </span>
                          </div>
                          <p className="muted slack-pr-info">{`+${pr.additions}/-${pr.deletions} · ${prInfo(pr).join(" · ")}`}</p>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <ul className="slack-per-pr" aria-label="PRs in the message">
                    {group.prs.map((pr) => (
                      <li key={pr.url}>
                        <p className="muted slack-pr-info">{`+${pr.additions}/-${pr.deletions} · ${prInfo(pr).join(" · ")}`}</p>
                      </li>
                    ))}
                  </ul>
                )}
                {members.length === 0 ? (
                  <p className="muted">Nothing is posted in this channel: no PR of it is checked.</p>
                ) : (
                  <>
                    {draft.kind === "post" && (
                      <p className="muted">
                        Posts to {direct ? <strong>{group.channel.name}</strong> : <code>{channel}</code>} about{" "}
                        {members.map((pr, index) => (
                          <span key={pr.url}>
                            {index > 0 && ", "}
                            <a href={pr.url} target="_blank" rel="noreferrer">{`${pr.repo}#${pr.number}`}</a>
                          </span>
                        ))}
                        .
                      </p>
                    )}
                    {!direct && (
                      <label className="slack-field">
                        <span className="slack-label">{members.length > 1 ? "Ask everyone" : "Ask"}</span>
                        <StableSelect
                          ariaLabel={`Ask everyone in ${label}`}
                          value={same ? (askedAbout[0] ?? "") : ""}
                          disabled={busy}
                          onChange={(value) => askAll(group, value)}
                          options={[
                            ...(askedAbout[0] == null || !same
                              ? [
                                  {
                                    value: "",
                                    label:
                                      members.length > 1 && askedAbout.some((who) => who !== null)
                                        ? "different people"
                                        : "nobody chosen",
                                    disabled: true,
                                  },
                                ]
                              : []),
                            ...candidateOptions(group),
                          ]}
                        />
                      </label>
                    )}
                    <label className="slack-field">
                      <span className="slack-label">Message</span>
                      <textarea
                        aria-label={`Message text for ${label}`}
                        value={texts[channel] ?? ""}
                        disabled={busy}
                        onChange={(event) =>
                          setTexts((current) => ({
                            ...current,
                            [channel]: event.target.value,
                          }))
                        }
                        rows={Math.min(Math.max((texts[channel] ?? "").split("\n").length + 1, 6), 18)}
                      />
                    </label>
                  </>
                )}
              </section>
            );
          })}
          {problem && (
            <p className="error" role="alert">
              {problem}
            </p>
          )}
          <p>
            <button
              type="button"
              className="merge-button"
              disabled={
                busy || sections.length === 0 || sections.some((group) => (texts[group.channel.id] ?? "").trim() === "")
              }
              onClick={send}
            >
              {phase.name === "sending"
                ? publish
                  ? `Publishing ${several ? "PRs" : "PR"} and posting in Slack…`
                  : "Sending…"
                : publish
                  ? `Publish ${several ? `${covered.length} PRs` : "PR"} and post in Slack${sections.length > 1 ? ` (${sections.length} channels)` : ""}`
                  : SEND_LABELS[draft.kind]}
            </button>{" "}
            <span className="muted">
              {publish
                ? `Confirms ${sections.length > 1 ? "these texts" : "this text"}, publishes ${toPublish.length > 1 ? "the PRs (a stack bottom first)" : "the PR"}, and posts in Slack in the background${sections.length > 1 ? ", one message per channel" : ""}. The card shows when it is done.`
                : "Sends exactly this text, with @names turned into mentions. It posts in the background: the card shows when it is done."}
            </span>
          </p>
        </div>
      )}
    </Dialog>
  );
}
