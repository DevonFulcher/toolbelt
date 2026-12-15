// The Tasks view: the work items of `tt work`, as cards indented by parent
// with the same rails as the Branches view. Tasks are created, edited, closed,
// commented on and deleted here (or with `tt work`). Each write answers 202 and
// runs in the background: the button reads in progress, the server's `work`
// event shows the result, and why a write failed shows on the card (or the form)
// until dismissed. The server pushes the whole list on every change; the page
// asks for it once when it has not been pushed yet.
import { Fragment, useCallback, useEffect, useMemo, useRef, useState, type CSSProperties, type FormEvent, type KeyboardEvent } from "react";
import {
  addWorkComment,
  createWork,
  deleteWork,
  fetchWork,
  fetchWorkItem,
  setWorkDependencies,
  startWorkChat,
  updateWork,
} from "../api/client";
import type { Tone, WorkComment, WorkItem } from "../api/generated";
import { formatAge } from "../logic/format";
import { railGuides } from "../logic/layout";
import { workCounts, workLayout, workStateOf, type WorkFilters } from "../logic/workLayout";
import {
  EMPTY_DRAFT,
  NEW_WORK,
  WORK_ACTION_TEXT,
  changesOf,
  createBody,
  draftOf,
  draftProblem,
  hasChanges,
  type WorkAction,
  type WorkBase,
  type WorkDraft,
} from "../logic/workOps";
import type { AppStore } from "../store/appStore";
import type { Counts } from "../store/selectors";
import { useApp, useAppStore } from "../store/StoreContext";
import { ChatLink, RUN_TEXT } from "./AgentsView";
import { lastChatRepo, rememberChatRepo } from "./runChat/chatRepo";
import { Rails, StubRow } from "./Card";
import { FilterBar } from "./FilterBar";
import { Pill, PillButton } from "./presentation";
import { WorkFields } from "./WorkForm";
import { useNow } from "./useNow";

const PRIORITY_TONE: Record<number, Tone> = { 0: "red", 1: "amber", 2: "accent", 3: "teal", 4: "gray" };
/** A description longer than this starts collapsed. */
const LONG_DESCRIPTION = 280;

export function TasksPage({ counts }: { counts: Counts }) {
  const store = useAppStore();
  const items = useApp((s) => s.work);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    if (store.getState().work === null) {
      fetchWork()
        .then((list) => store.getState().workChanged(list.items))
        .catch((failure: unknown) => setError(failure instanceof Error ? failure.message : String(failure)));
    }
  }, [store]);
  return (
    <>
      <FilterBar counts={counts} />
      {items !== null && <NewTaskForm items={items} />}
      {items === null ? (
        <div className="empty">{error ? `Could not load the tasks: ${error}` : "Loading the tasks…"}</div>
      ) : (
        <TasksBody items={items} />
      )}
    </>
  );
}

function TasksBody({ items }: { items: WorkItem[] }) {
  const view = useApp((s) => s.view);
  const filters: WorkFilters = useMemo(() => ({ ...view.work, q: view.q }), [view.work, view.q]);
  const entries = useMemo(() => workLayout(items, filters), [items, filters]);
  const guides = useMemo(() => railGuides(entries), [entries]);
  const byId = useMemo(() => new Map(items.map((item) => [item.id, item])), [items]);
  const { shown, total } = workCounts(items, filters);
  const focus = useApp((s) => s.workFocus);
  const store = useAppStore();
  // The task just created: scroll to it (showing everything if the filters hide it).
  useEffect(() => {
    if (focus && items.some((item) => item.id === focus)) {
      showTask(store, focus);
      store.getState().clearWorkFocus();
    }
  }, [focus, items, store]);
  if (items.length === 0) {
    return (
      <div className="empty">
        {"No tasks yet. Create one with "}
        <code>tt work create &quot;title&quot; -p 1</code>
        {", or press New task above."}
      </div>
    );
  }
  return (
    <div className="cards-wrap" id="tasks-wrap">
      <div className="tasks-count" aria-live="polite">{`${shown} of ${total} tasks`}</div>
      {entries.length === 0 && <div className="empty">No tasks match the current filters.</div>}
      <div className="cards cards-stacked" id="tasks">
        {entries.map((entry, index) => {
          const item = byId.get(entry.id);
          if (!item) return null;
          return (
            <Fragment key={entry.id}>
              {entry.context ? (
                <StubRow
                  id={entry.id}
                  depth={entry.depth}
                  rails={guides[index]}
                  title="Not shown as a card: closed, or left out by the filters. Kept so its children stay under it."
                >
                  <span>↳</span>
                  <span className="branch">{entry.id}</span>
                  <span>{item.title}</span>
                  <span>{item.status === "closed" ? "closed" : "open"}</span>
                </StubRow>
              ) : (
                <WorkCard item={item} byId={byId} depth={entry.depth} rails={guides[index]} />
              )}
            </Fragment>
          );
        })}
      </div>
    </div>
  );
}

/** What the state pill says and its tone. */
export function stateOf(item: WorkItem, byId: ReadonlyMap<string, WorkItem>): { text: string; tone: Tone } | null {
  const state = workStateOf(item);
  if (state === "closed") return { text: item.close_reason ? `Closed: ${item.close_reason}` : "Closed", tone: "gray" };
  if (state === "in_progress") {
    return { text: `In progress by ${item.claims.map((claim) => claim.holder).join(", ")}`, tone: "purple" };
  }
  if (state === "blocked") return { text: `Blocked by ${openBlockers(item, byId).join(", ")}`, tone: "orange" };
  if (state === "ready") return { text: "Ready", tone: "green" };
  return null;
}

function openBlockers(item: WorkItem, byId: ReadonlyMap<string, WorkItem>): string[] {
  return item.depends_on
    .filter((dep) => dep.kind === "blocks" && byId.get(dep.id)?.status !== "closed")
    .map((dep) => dep.id);
}

/** Scrolls to and focuses the card of `id`; false when it is not on the page. */
function goTo(id: string): boolean {
  const card = document.querySelector<HTMLElement>(`#tasks [data-id="${CSS.escape(id)}"]`);
  if (!card) return false;
  card.tabIndex = -1;
  card.scrollIntoView({ block: "center" });
  card.focus({ preventScroll: true });
  return true;
}

/** Goes to the card of `id`; when the filters hide it, shows everything first. */
function showTask(store: AppStore, id: string): void {
  if (goTo(id)) return;
  const view = store.getState().view;
  store.getState().setView({ ...view, q: "", work: { status: "all", priority: "", state: "" } });
  window.setTimeout(() => goTo(id), 0);
}

function DependencyChips({ label, ids }: { label: string; ids: string[] }) {
  const store = useAppStore();
  if (ids.length === 0) return null;
  const open = (id: string) => showTask(store, id);
  return (
    <span className="work-deps">
      <span className="work-deps-label">{label}</span>
      {ids.map((id) => (
        <button key={id} type="button" className="work-dep" title={`Go to ${id}`} onClick={() => open(id)}>
          {id}
        </button>
      ))}
    </span>
  );
}

function Description({ text }: { text: string }) {
  const long = text.length > LONG_DESCRIPTION || text.split("\n").length > 5;
  const [expanded, setExpanded] = useState(false);
  if (!text) return null;
  return (
    <div className="work-description">
      <p className={long && !expanded ? "clamped" : undefined}>{text}</p>
      {long && (
        <button type="button" className="work-more" aria-expanded={expanded} onClick={() => setExpanded(!expanded)}>
          {expanded ? "Show less" : "Show more"}
        </button>
      )}
    </div>
  );
}

/** The button that sends a form: a filled pill (PillButton is never a submit button). */
function SubmitButton({ disabled, children }: { disabled: boolean; children: string }) {
  return (
    <button type="submit" className="pill pill-button tone-green pill-solid" disabled={disabled}>
      {children}
    </button>
  );
}

function errorText(failure: unknown): string {
  return failure instanceof Error ? failure.message : String(failure);
}

/** Why the last write to `key` failed, with a button to dismiss it. */
function WorkFailure({ opKey }: { opKey: string }) {
  const store = useAppStore();
  const error = useApp((s) => s.workOps[opKey]?.error ?? null);
  if (error === null) return null;
  return (
    <div className="error work-failure" role="alert">
      <span>{error}</span>{" "}
      <button type="button" className="work-more" onClick={() => store.getState().workActionDismissed(opKey)}>
        Dismiss
      </button>
    </div>
  );
}

/** Escape cancels, from any field. (Enter in a single-line field submits the form.) */
function cancelOnEscape(cancel: () => void) {
  return (event: KeyboardEvent<HTMLElement>) => {
    if (event.key === "Escape") {
      event.stopPropagation();
      cancel();
    }
  };
}

/**
 * Runs a write: marks it in progress at once, sends it, and on a refusal shows
 * the reason. `sent` turns true once the server accepted it; the card or form
 * closes when the live event ended the action (`done`).
 */
function useWrite(key: string, onDone: () => void) {
  const store = useAppStore();
  const op = useApp((s) => s.workOps[key]);
  const [sent, setSent] = useState(false);
  useEffect(() => {
    if (op?.error) setSent(false);
    else if (sent && !op) {
      setSent(false);
      onDone();
    }
  }, [op, sent, onDone]);
  const run = (action: WorkAction, base: Omit<WorkBase, "ids">, request: () => Promise<void>) => {
    store.getState().workActionStarted(key, action, base);
    request()
      .then(() => setSent(true))
      .catch((failure: unknown) => store.getState().workActionFailed(key, errorText(failure)));
  };
  return { op, run, pending: op?.action ?? null };
}

function NewTaskForm({ items }: { items: WorkItem[] }) {
  const open = useApp((s) => s.workFormOpen);
  if (!open) return null;
  return <NewTaskFormBody items={items} />;
}

function NewTaskFormBody({ items }: { items: WorkItem[] }) {
  const store = useAppStore();
  const [draft, setDraft] = useState<WorkDraft>(EMPTY_DRAFT);
  const [invalid, setInvalid] = useState<string | null>(null);
  const close = useMemo(() => () => store.getState().setWorkFormOpen(false), [store]);
  const { run, pending } = useWrite(NEW_WORK, close);
  const cancel = () => {
    store.getState().workActionDismissed(NEW_WORK);
    close();
  };
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const problem = draftProblem(draft);
    setInvalid(problem);
    if (problem) return;
    run("creating", {}, () => createWork(createBody(draft)));
  };
  return (
    <form className="card work-form" aria-label="New task" onSubmit={submit} onKeyDown={cancelOnEscape(pending ? () => undefined : cancel)}>
      <WorkFields draft={draft} onChange={setDraft} candidates={items} disabled={pending !== null} autoFocus />
      {invalid && (
        <div className="error" role="alert">
          {invalid}
        </div>
      )}
      <WorkFailure opKey={NEW_WORK} />
      <div className="work-actions">
        <SubmitButton disabled={pending !== null}>
          {pending ? WORK_ACTION_TEXT[pending] : "Create task"}
        </SubmitButton>
        <PillButton disabled={pending !== null} onClick={cancel}>
          Cancel
        </PillButton>
      </div>
    </form>
  );
}

type Mode = "view" | "editing" | "closing" | "deleting" | "chatting";

function WorkCard({
  item,
  byId,
  depth,
  rails,
}: {
  item: WorkItem;
  byId: ReadonlyMap<string, WorkItem>;
  depth: number;
  rails: ReturnType<typeof railGuides>[number];
}) {
  const now = useNow();
  const state = stateOf(item, byId);
  const age = (iso: string) => formatAge((now - Date.parse(iso)) / 1000);
  const [mode, setMode] = useState<Mode>("view");
  const [showComments, setShowComments] = useState(false);
  const store = useAppStore();
  // A chat that was started opens its page once the task shows it; any other action returns to the card.
  const modeNow = useRef(mode);
  modeNow.current = mode;
  const backToView = useCallback(() => {
    if (modeNow.current === "chatting") {
      const newest = store.getState().work?.find((candidate) => candidate.id === item.id)?.chats[0];
      if (newest) store.getState().openRun(newest.run_id);
    }
    setMode("view");
  }, [store, item.id]);
  const { run, pending } = useWrite(item.id, backToView);
  const busy = pending !== null;
  const dismissFailure = () => store.getState().workActionDismissed(item.id);
  const cancel = () => {
    dismissFailure();
    setMode("view");
  };
  const closed = item.status === "closed";
  return (
    <article className="card work-card" data-id={item.id} style={{ "--depth": depth } as CSSProperties}>
      <Rails rails={rails} />
      {mode === "editing" ? (
        <EditForm item={item} byId={byId} run={run} pending={pending} onCancel={cancel} />
      ) : (
        <>
          <div className="work-head">
            <span className="work-id">{item.id}</span>
            <h3 className="work-title">{item.title}</h3>
            <span className="work-labelled">
              <span className="work-label">Priority</span>
              <Pill tone={PRIORITY_TONE[item.priority] ?? "gray"} title="Priority (P0 is the highest)">{`P${item.priority}`}</Pill>
            </span>
            <span className="work-labelled">
              <span className="work-label">Status</span>
              <span className="work-status">{item.status}</span>
            </span>
            {state && (
              <span className="work-labelled">
                <span className="work-label">State</span>
                <Pill tone={state.tone}>{state.text}</Pill>
              </span>
            )}
          </div>
          <Description text={item.description} />
        </>
      )}
      <div className="work-meta">
        <DependencyChips label="Depends on" ids={item.depends_on.filter((d) => d.kind === "blocks").map((d) => d.id)} />
        <DependencyChips label="Blocks" ids={item.blocks.filter((d) => d.kind === "blocks").map((d) => d.id)} />
        {item.parent_id && <span title="Parent">{`under ${item.parent_id}`}</span>}
        {item.comment_count > 0 && <span>{`${item.comment_count} comment${item.comment_count === 1 ? "" : "s"}`}</span>}
        <span title={item.created_at}>{`created ${age(item.created_at)} ago`}</span>
        <span title={item.updated_at}>{`updated ${age(item.updated_at)} ago`}</span>
      </div>
      {mode === "view" && (
        <div className="work-actions" onKeyDown={cancelOnEscape(() => undefined)}>
          <PillButton disabled={busy} onClick={() => setMode("editing")}>
            Edit
          </PillButton>
          {closed ? (
            <PillButton disabled={busy} onClick={() => run("reopening", { updated_at: item.updated_at }, () => updateWork(item.id, { status: "open" }))}>
              {pending === "reopening" ? WORK_ACTION_TEXT.reopening : "Reopen"}
            </PillButton>
          ) : (
            <PillButton disabled={busy} onClick={() => setMode("closing")}>
              Close
            </PillButton>
          )}
          <PillButton tone="red" disabled={busy} onClick={() => setMode("deleting")}>
            Delete
          </PillButton>
          {!closed && (
            <PillButton disabled={busy} aria-haspopup="dialog" onClick={() => setMode("chatting")}>
              Start chat
            </PillButton>
          )}
          <PillButton aria-expanded={showComments} onClick={() => setShowComments(!showComments)}>
            {showComments ? "Hide comments" : "Comments"}
          </PillButton>
        </div>
      )}
      <TaskChats chats={item.chats} />
      {mode === "chatting" && <ChatForm item={item} run={run} pending={pending} onCancel={cancel} />}
      {mode === "closing" && <CloseForm item={item} run={run} pending={pending} onCancel={cancel} />}
      {mode === "deleting" && <DeleteConfirm item={item} run={run} pending={pending} onCancel={cancel} />}
      {mode === "view" && !showComments && <WorkFailure opKey={item.id} />}
      {showComments && <WorkComments item={item} run={run} pending={pending} />}
    </article>
  );
}

type Run = ReturnType<typeof useWrite>["run"];

function EditForm({
  item,
  byId,
  run,
  pending,
  onCancel,
}: {
  item: WorkItem;
  byId: ReadonlyMap<string, WorkItem>;
  run: Run;
  pending: WorkAction | null;
  onCancel: () => void;
}) {
  const [draft, setDraft] = useState<WorkDraft>(() => draftOf(item));
  const [invalid, setInvalid] = useState<string | null>(null);
  const candidates = useMemo(() => [...byId.values()].filter((other) => other.id !== item.id), [byId, item.id]);
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const problem = draftProblem(draft);
    setInvalid(problem);
    if (problem) return;
    const changes = changesOf(item, draft);
    if (!hasChanges(changes)) {
      onCancel();
      return;
    }
    const fields = Object.keys(changes.patch).length > 0;
    run(
      "saving",
      { ...(fields ? { updated_at: item.updated_at } : {}), ...(changes.dependsOn ? { depends_on: changes.dependsOn } : {}) },
      async () => {
        if (fields) await updateWork(item.id, changes.patch);
        if (changes.dependsOn) await setWorkDependencies(item.id, changes.dependsOn);
      },
    );
  };
  return (
    <form className="work-form" aria-label={`Edit ${item.id}`} onSubmit={submit} onKeyDown={cancelOnEscape(pending ? () => undefined : onCancel)}>
      <WorkFields draft={draft} onChange={setDraft} candidates={candidates} disabled={pending !== null} autoFocus />
      {invalid && (
        <div className="error" role="alert">
          {invalid}
        </div>
      )}
      <WorkFailure opKey={item.id} />
      <div className="work-actions">
        <SubmitButton disabled={pending !== null}>
          {pending ? WORK_ACTION_TEXT[pending] : "Save"}
        </SubmitButton>
        <PillButton disabled={pending !== null} onClick={onCancel}>
          Cancel
        </PillButton>
      </div>
    </form>
  );
}

/** A task's chats (one per session, newest first), each a link to its page. */
function TaskChats({ chats }: { chats: WorkItem["chats"] }) {
  if (chats.length === 0) return null;
  return (
    <ul className="work-chats" aria-label="Chats">
      {chats.map((chat) => (
        <li key={chat.run_id}>
          <ChatLink runId={chat.run_id}>{`Chat: ${chat.repo}${chat.branch ? ` ${chat.branch}` : ""}`}</ChatLink>
          <span className={`pill tone-${chat.state === "running" ? "purple" : chat.state === "failed" ? "red" : "gray"}`}>
            {chat.state === "running" ? "working" : ((RUN_TEXT as Record<string, string>)[chat.state] ?? chat.state)}
          </span>
          <span className="muted">{`${chat.messages} message${chat.messages === 1 ? "" : "s"}`}</span>
        </li>
      ))}
    </ul>
  );
}

/** Starts a chat on the task: an agent in a new worktree of the chosen repo, with an optional first message. */
function ChatForm({ item, run, pending, onCancel }: { item: WorkItem; run: Run; pending: WorkAction | null; onCancel: () => void }) {
  const repos = useApp((s) => s.repos);
  const [repoId, setRepoId] = useState<number | null>(() => {
    const last = lastChatRepo();
    return repos.some((repo) => repo.id === last) ? last : (repos[0]?.id ?? null);
  });
  const [text, setText] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (pending || repoId === null) return;
    rememberChatRepo(repoId);
    run("chatting", { chats: item.chats.length }, () => startWorkChat(item.id, repoId, text.trim()));
  };
  return (
    <form className="work-confirm" aria-label={`Start a chat on ${item.id}`} onSubmit={submit} onKeyDown={cancelOnEscape(pending ? () => undefined : onCancel)}>
      <label className="work-field">
        Repo
        <select value={repoId ?? ""} disabled={pending !== null} onChange={(event) => setRepoId(Number(event.target.value))}>
          {repos.map((repo) => (
            <option key={repo.id} value={repo.id}>
              {repo.name}
            </option>
          ))}
        </select>
      </label>
      <label className="work-field">
        First message (optional)
        <textarea
          rows={3}
          value={text}
          placeholder="Work on this task."
          disabled={pending !== null}
          autoFocus
          onChange={(event) => setText(event.target.value)}
        />
      </label>
      <WorkFailure opKey={item.id} />
      <div className="work-actions">
        <SubmitButton disabled={pending !== null || repoId === null}>
          {pending ? WORK_ACTION_TEXT[pending] : "Start chat"}
        </SubmitButton>
        <PillButton disabled={pending !== null} onClick={onCancel}>
          Cancel
        </PillButton>
      </div>
    </form>
  );
}

function CloseForm({ item, run, pending, onCancel }: { item: WorkItem; run: Run; pending: WorkAction | null; onCancel: () => void }) {
  const [reason, setReason] = useState("");
  const submit = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const text = reason.trim();
    run("closing", { updated_at: item.updated_at }, () =>
      updateWork(item.id, { status: "closed", ...(text ? { close_reason: text } : {}) }),
    );
  };
  return (
    <form className="work-confirm" aria-label={`Close ${item.id}`} onSubmit={submit} onKeyDown={cancelOnEscape(pending ? () => undefined : onCancel)}>
      <label className="work-field">
        Reason (optional)
        <input type="text" value={reason} disabled={pending !== null} autoFocus onChange={(event) => setReason(event.target.value)} />
      </label>
      <WorkFailure opKey={item.id} />
      <div className="work-actions">
        <SubmitButton disabled={pending !== null}>
          {pending ? WORK_ACTION_TEXT[pending] : "Close task"}
        </SubmitButton>
        <PillButton disabled={pending !== null} onClick={onCancel}>
          Cancel
        </PillButton>
      </div>
    </form>
  );
}

function DeleteConfirm({ item, run, pending, onCancel }: { item: WorkItem; run: Run; pending: WorkAction | null; onCancel: () => void }) {
  return (
    <div className="work-confirm" role="group" aria-label={`Delete ${item.id}`} onKeyDown={cancelOnEscape(pending ? () => undefined : onCancel)}>
      <p>
        {`Delete ${item.id}? Its dependency links and comments are removed and its children become top-level tasks. This cannot be undone.`}
      </p>
      <WorkFailure opKey={item.id} />
      <div className="work-actions">
        <PillButton tone="red" disabled={pending !== null} autoFocus onClick={() => run("deleting", {}, () => deleteWork(item.id))}>
          {pending ? WORK_ACTION_TEXT[pending] : "Delete task"}
        </PillButton>
        <PillButton disabled={pending !== null} onClick={onCancel}>
          Cancel
        </PillButton>
      </div>
    </div>
  );
}

type Detail = { comments: WorkComment[] } | { error: string } | null;

/** The comments of a task (fetched when shown, and again when they change) and a box to add one. */
function WorkComments({ item, run, pending }: { item: WorkItem; run: Run; pending: WorkAction | null }) {
  const now = useNow();
  const [detail, setDetail] = useState<Detail>(null);
  const [body, setBody] = useState("");
  useEffect(() => {
    let current = true;
    fetchWorkItem(item.id)
      .then((fetched) => current && setDetail({ comments: fetched.comments }))
      .catch((failure: unknown) => current && setDetail({ error: errorText(failure) }));
    return () => {
      current = false;
    };
  }, [item.id, item.comment_count]);
  const post = () => {
    const text = body.trim();
    if (!text || pending) return;
    run("commenting", { comment_count: item.comment_count }, async () => {
      await addWorkComment(item.id, text);
      setBody("");
    });
  };
  return (
    <div className="work-comments">
      {detail === null && <span className="muted">Loading the comments…</span>}
      {detail && "error" in detail && <div className="error">{`Could not load the comments: ${detail.error}`}</div>}
      {detail && "comments" in detail && detail.comments.length === 0 && <span className="muted">No comments yet.</span>}
      {detail && "comments" in detail && (
        <ul>
          {detail.comments.map((comment) => (
            <li key={comment.id}>
              <span className="work-comment-head">{`${comment.author} · ${formatAge((now - Date.parse(comment.created_at)) / 1000)} ago`}</span>
              <p>{comment.body}</p>
            </li>
          ))}
        </ul>
      )}
      <textarea
        aria-label="Add a comment"
        rows={2}
        placeholder="Add a comment (Cmd/Ctrl+Enter to post)"
        value={body}
        disabled={pending !== null}
        onChange={(event) => setBody(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) post();
        }}
      />
      <div className="work-actions">
        <PillButton disabled={pending !== null || !body.trim()} onClick={post}>
          {pending === "commenting" ? WORK_ACTION_TEXT.commenting : "Add comment"}
        </PillButton>
      </div>
      <WorkFailure opKey={item.id} />
    </div>
  );
}
