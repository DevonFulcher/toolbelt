// A run's chat page (`?view=agents&run=<id>`): a sticky header with the run's
// facts, the transcript, and a composer pinned at the bottom for chatting back.
import { Fragment, useEffect, useMemo, useRef, useState } from "react";
import { formatElapsed, formatAbsolute } from "../../logic/format";
import { buildItems, footersFor } from "../../logic/runChat/entries";
import {
  latestRun,
  type RunChat,
  type RunHeader,
} from "../../logic/runChat/types";
import { formatTokens } from "../../logic/spendFormat";
import type { Counts } from "../../store/selectors";
import { DEFAULT_STATE } from "../../logic/viewState";
import { useApp, useAppStore } from "../../store/StoreContext";
import { RUN_TEXT, RUN_TONE, TRIGGER_LABEL, runCost } from "../AgentsView";
import { FilterBar } from "../FilterBar";
import { useNow } from "../useNow";
import { ItemView, PendingMessage } from "./ChatEntries";
import { Markdown } from "./Markdown";
import { RunChatComposer } from "./RunChatComposer";
import { StopControl } from "./StopControl";
import { useRunChat } from "./useRunChat";
import { useStickToBottom } from "./useStickToBottom";
import "./runChat.css";

/** Items drawn at most; "Load earlier" draws more, so a long run keeps a small page. */
export const RENDER_ITEMS = 150;

const triggerLabel = (trigger: string): string =>
  (TRIGGER_LABEL as Record<string, string>)[trigger] ?? trigger;

/** The branch: its card in the Branches view when it is tracked, else a search for its name. */
function BranchLink({ run }: { run: RunHeader }) {
  const store = useAppStore();
  const tracked = useApp((s) => run.id in s.branchesById);
  return (
    <a
      href={
        tracked
          ? `?root=${encodeURIComponent(run.id)}`
          : `?q=${encodeURIComponent(run.branch)}`
      }
      className="branch"
      title="Show this branch's card"
      onClick={(event) => {
        event.preventDefault();
        if (tracked)
          store
            .getState()
            .setView({ ...DEFAULT_STATE, view: "stacked", root: run.id });
        else
          store
            .getState()
            .setView({ ...DEFAULT_STATE, view: "stacked", q: run.branch });
      }}
    >
      {run.branch}
    </a>
  );
}

/** The task the chat was started from: the Tasks page, showing it. */
function TaskLink({ id }: { id: string }) {
  const store = useAppStore();
  return (
    <a
      href={`?view=tasks&q=${encodeURIComponent(id)}&status=all`}
      className="chat-task-link"
      title="Show this task"
      onClick={(event) => {
        event.preventDefault();
        store
          .getState()
          .setView({
            ...DEFAULT_STATE,
            view: "tasks",
            q: id,
            work: { status: "all", priority: "", state: "" },
          });
      }}
    >
      {`task ${id}`}
    </a>
  );
}

function Fact({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <span className="chat-fact">
      <span className="chat-fact-label">{label}</span>
      {children}
    </span>
  );
}

export function duration(run: RunHeader, now: number): number | null {
  if (run.duration_seconds !== null) return run.duration_seconds;
  const started = Date.parse(run.started_at);
  const end = run.ended_at ? Date.parse(run.ended_at) : now;
  return Number.isNaN(started) ? null : Math.max(0, (end - started) / 1000);
}

function Header({ chat }: { chat: RunChat }) {
  const store = useAppStore();
  const now = useNow();
  const run = latestRun(chat);
  // A chat is a session: its cost, turns, time and tokens are those of every turn.
  const turnSeconds = chat.runs.map((r) => duration(r, now));
  const seconds = turnSeconds.some((n) => n === null)
    ? null
    : turnSeconds.reduce<number>((sum, n) => sum + (n ?? 0), 0);
  const cost = chat.runs.reduce((sum, r) => sum + r.cost_usd, 0);
  const turns = chat.runs.reduce((sum, r) => sum + r.turns, 0);
  const tokens = chat.runs.reduce(
    (sum, r) =>
      sum +
      r.tokens.input +
      r.tokens.output +
      r.tokens.cache_read +
      r.tokens.cache_creation,
    0,
  );
  return (
    <header className="chat-header">
      <div className="chat-header-main">
        <a
          className="chat-back"
          href="?view=agents"
          onClick={(event) => {
            event.preventDefault();
            store.getState().setView({ ...store.getState().view, run: "" });
          }}
        >
          ← Agents
        </a>
        <h2 className="chat-title">
          {`${triggerLabel(chat.runs[0].job)} on `}
          <BranchLink run={chat.runs[0]} />
          {run.work_item_id && <TaskLink id={run.work_item_id} />}
        </h2>
        <span className={`pill tone-${RUN_TONE[run.state]}`}>
          {RUN_TEXT[run.state]}
        </span>
        {chat.running && <StopControl runId={run.run_id} />}
      </div>
      <div className="chat-facts">
        {run.repo !== null && <Fact label="Repo">{run.repo}</Fact>}
        <Fact label="Model">{run.model}</Fact>
        {seconds !== null && (
          <Fact label="Duration">{formatElapsed(seconds)}</Fact>
        )}
        <Fact label="Cost">{runCost(cost)}</Fact>
        <Fact label="Turns">{String(turns)}</Fact>
        <Fact label="Tokens">{formatTokens(tokens)}</Fact>
        {run.pr_url && (
          <Fact label="PR">
            <a href={run.pr_url} target="_blank" rel="noopener noreferrer">
              {run.pr_url.replace(/^https?:\/\/github\.com\//, "")}
            </a>
          </Fact>
        )}
        <details className="chat-more">
          <summary>Details</summary>
          <dl>
            <dt>{chat.runs.length === 1 ? "Run" : "Runs"}</dt>
            <dd>
              {chat.runs.map((r) => (
                <div
                  key={r.run_id}
                >{`${r.run_id}: ${triggerLabel(r.job)}, ${RUN_TEXT[r.state]}, ${runCost(r.cost_usd)}`}</div>
              ))}
            </dd>
            <dt>Started</dt>
            <dd>{formatAbsolute(Date.parse(run.started_at))}</dd>
            {run.ended_at && (
              <>
                <dt>Ended</dt>
                <dd>{formatAbsolute(Date.parse(run.ended_at))}</dd>
              </>
            )}
            {run.session_id && (
              <>
                <dt>Session</dt>
                <dd>{run.session_id}</dd>
              </>
            )}
            {run.worktree && (
              <>
                <dt>Worktree</dt>
                <dd>{run.worktree}</dd>
              </>
            )}
            {run.claim && (
              <>
                <dt>Claim</dt>
                <dd>{run.claim}</dd>
              </>
            )}
            {run.stop_reason && (
              <>
                <dt>Stop reason</dt>
                <dd>{run.stop_reason}</dd>
              </>
            )}
          </dl>
        </details>
      </div>
    </header>
  );
}

/** How the run ended: status, cost, turns and the agent's summary, unless the message just above already says exactly that. */
function EndCard({
  run,
  earlier,
  saidAbove,
}: {
  run: RunHeader;
  earlier: boolean;
  saidAbove: string | null;
}) {
  return (
    <section
      className={`chat-end tone-${RUN_TONE[run.state]}${earlier ? " earlier" : ""}`}
      aria-label="How the run ended"
    >
      <div className="chat-end-head">
        <span className={`pill tone-${RUN_TONE[run.state]}`}>
          {RUN_TEXT[run.state]}
        </span>
        <span className="muted">{`${runCost(run.cost_usd)} · ${run.turns} turns`}</span>
        {run.stop_reason && run.stop_reason !== run.state && (
          <span className="muted">{`stopped: ${run.stop_reason.replace("_", " ")}`}</span>
        )}
      </div>
      {run.error ? (
        <p className="error">{run.error}</p>
      ) : run.summary && run.summary.trim() !== saidAbove?.trim() ? (
        <Markdown text={run.summary} />
      ) : null}
    </section>
  );
}

export function RunChatView({
  runId,
  fetchImpl = fetch,
}: {
  runId: string;
  fetchImpl?: typeof fetch;
}) {
  const { chat, loadError, loadingEarlier, loadEarlier, send } = useRunChat(
    runId,
    fetchImpl,
  );
  const [rendered, setRendered] = useState(RENDER_ITEMS);
  const items = useMemo(() => buildItems(chat?.entries ?? []), [chat?.entries]);
  const shown =
    items.length > rendered ? items.slice(items.length - rendered) : items;
  const hidden = items.length - shown.length;
  const lastIndex = chat?.entries[chat.entries.length - 1]?.index ?? -1;
  const last = chat?.entries[chat.entries.length - 1];
  const signature = `${lastIndex}:${chat?.entries.length ?? 0}:${last?.kind === "tool" && last.pending ? "p" : ""}:${chat?.pending.length ?? 0}:${chat?.running ?? false}`;
  const { unseen, keepPosition, toBottom } = useStickToBottom(
    signature,
    shown[0]?.key ?? "",
  );
  const [sendCount, setSendCount] = useState(0);
  const sent = useRef(0);
  useEffect(() => {
    if (sendCount !== sent.current) {
      sent.current = sendCount;
      toBottom();
    }
  }, [sendCount, toBottom]);

  if (chat === undefined) {
    return loadError === null ? (
      <div className="empty">Loading the conversation…</div>
    ) : (
      <div className="empty error">{`Could not load the conversation: ${loadError}`}</div>
    );
  }
  const earlier = hidden > 0 || chat.hasEarlier;
  const footers = footersFor(shown, chat.runs);
  return (
    <section className="run-chat" aria-label={`Chat: ${chat.runs[0].branch}`}>
      <Header chat={chat} />
      <div className="chat-transcript" role="log" aria-label="Conversation">
        {earlier && (
          <div className="chat-earlier">
            <button
              type="button"
              disabled={loadingEarlier}
              onClick={() => {
                keepPosition();
                if (hidden > 0) setRendered((n) => n + RENDER_ITEMS);
                else
                  void loadEarlier().then(() =>
                    setRendered((n) => n + RENDER_ITEMS),
                  );
              }}
            >
              {loadingEarlier
                ? "Loading…"
                : hidden > 0
                  ? `Load earlier (${hidden} more loaded)`
                  : "Load earlier"}
            </button>
            {loadError && (
              <span className="error" role="alert">
                {loadError}
              </span>
            )}
          </div>
        )}
        {items.length === 0 && chat.pending.length === 0 && (
          <p className="chat-empty">Nothing has been said yet.</p>
        )}
        {shown.map((item) => (
          <Fragment key={item.key}>
            <ItemView item={item} />
            {footers.get(item.key)?.map((run) => (
              <EndCard
                key={run.run_id}
                run={run}
                earlier={run !== latestRun(chat)}
                saidAbove={item.kind === "assistant" ? item.entry.text : null}
              />
            ))}
          </Fragment>
        ))}
        {chat.pending.map((send) => (
          <PendingMessage key={send.localId} send={send} />
        ))}
        {chat.running && (
          <div className="chat-row left">
            <div
              className="chat-typing"
              role="status"
              aria-label="The agent is working"
            >
              <span /> <span /> <span />
              <em>working…</em>
            </div>
          </div>
        )}
      </div>
      {unseen && (
        <button type="button" className="chat-new" onClick={toBottom}>
          New messages ↓
        </button>
      )}
      <RunChatComposer
        runId={runId}
        chat={chat}
        onSend={(text) => {
          setSendCount((n) => n + 1);
          return send(text);
        }}
      />
    </section>
  );
}

export function RunChatPage({
  counts,
  runId,
}: {
  counts: Counts;
  runId: string;
}) {
  return (
    <>
      <FilterBar counts={counts} />
      <RunChatView key={runId} runId={runId} />
    </>
  );
}
