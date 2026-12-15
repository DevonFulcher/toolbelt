// The review view: the files changed between two revisions of a repo, laid out
// as a file tree, then every file as a card with its diff in a
// read-only merge view. The page opens from a cheap list of the files; each
// file's diff is fetched, and its editor built, only once its card is near the
// screen. Hover shows what a language server says about the code under the
// pointer; Cmd/Ctrl-click opens its definition below. Everything is read from git
// when asked for: nothing here is pushed by the server.
import { EditorView } from "@codemirror/view";
import { type CSSProperties, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  addReviewComment,
  approveAllFiles,
  decideFile,
  deleteReviewComment,
  fetchPersonalReview,
  fetchReviewComments,
  fetchReviewFile,
  fetchReviewFiles,
  fetchSinceViewed,
  fetchReviewText,
  fetchReviewThreads,
  fetchViewedState,
  importViewed,
  putAllViewed,
  putViewed,
  type ReviewRevisions,
  type ReviewSide,
  sendReviewCommentAgain,
  submitReview,
} from "../api/client";
import type {
  PersonalReviewState,
  ReviewChangedFile,
  ReviewComment,
  ReviewDefinitionTarget,
  ReviewCommentList,
  ReviewSinceViewed,
  ReviewThread,
  ReviewVerdict,
} from "../api/generated";
import { ReviewDiffLoader } from "../logic/reviewLoader";
import { groupByPath } from "../logic/reviewComments";
import { buildTree, treeFiles } from "../logic/reviewTree";
import {
  type DiffMode,
  loadDiffMode,
  forgetLegacyViewedRevisions,
  legacyViewedRevisions,
  parseSinceKey,
  saveDiffMode,
  setViewedRevision,
  viewedSinceRequests,
  type ViewedRevisions,
} from "../logic/reviewSince";
import {
  countViewed,
  forgetLegacyViewed,
  isViewed,
  legacyViewed,
  remainingLines,
  setViewed,
  type ViewedMarks,
} from "../logic/reviewViewed";
import type { Counts } from "../store/selectors";
import { useApp, useAppStore } from "../store/StoreContext";
import { FilterBar } from "./FilterBar";
import { ReviewFileCard, type ReviewJump, type ReviewLayout } from "./ReviewFileCard";
import type { CommentActions } from "./ReviewComments";
import { ReviewProgressBar } from "./ReviewProgressBar";
import { ReviewSummary } from "./ReviewSummary";
import { ReviewFileTree } from "./ReviewFileTree";
import { readOnlyExtensions } from "./reviewEditor";
import "./review.css";

type Load<T> = { state: "ready"; data: T } | { state: "error"; message: string };

/** What `load` returns for `key`, `null` while it is on its way. */
function useLoad<T>(key: string | null, load: () => Promise<T>): Load<T> | null {
  const [loaded, setLoaded] = useState<{ key: string; result: Load<T> } | null>(null);
  const loadRef = useRef(load);
  useEffect(() => {
    loadRef.current = load;
  });
  useEffect(() => {
    if (key === null) return;
    let current = true;
    loadRef
      .current()
      .then((data) => current && setLoaded({ key, result: { state: "ready", data } }))
      .catch(
        (failure: unknown) =>
          current &&
          setLoaded({
            key,
            result: { state: "error", message: failure instanceof Error ? failure.message : String(failure) },
          }),
      );
    return () => {
      current = false;
    };
  }, [key]);
  return loaded !== null && loaded.key === key ? loaded.result : null;
}

const NO_COMMENTS: ReviewComment[] = [];
const NO_THREADS: ReviewThread[] = [];

/** The branch's comments (reloaded when ``refreshKey`` changes, which it does as each moves on
 * towards its agent's answer) and what adds, resends and dismisses them: the list follows each
 * write without asking the server again. */
function useReviewComments(revisions: ReviewRevisions | null, branch: string, refreshKey: string) {
  const [list, setList] = useState<ReviewCommentList | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  useEffect(() => {
    if (revisions === null) return;
    let current = true;
    fetchReviewComments({ ...revisions, branch })
      .then((found) => {
        if (!current) return;
        setList(found);
        setProblem(null);
      })
      .catch((failure: unknown) => current && setProblem(failure instanceof Error ? failure.message : String(failure)));
    return () => {
      current = false;
    };
  }, [revisions, branch, refreshKey]);
  const actions = useMemo<CommentActions>(
    () => ({
      add: async (comment) => {
        if (revisions === null) throw new Error("The files are not listed yet.");
        const added = await addReviewComment({ ...comment, repo: revisions.repo, branch, base: revisions.base, head: revisions.head });
        setList((previous) => previous && { ...previous, comments: [...previous.comments, added] });
      },
      sendAgain: async (id) => {
        await sendReviewCommentAgain(id);
        setList(
          (previous) =>
            previous && { ...previous, comments: previous.comments.map((c) => (c.id === id ? { ...c, state: "sending", error: null } : c)) },
        );
      },
      remove: async (id) => {
        await deleteReviewComment(id);
        setList((previous) => previous && { ...previous, comments: previous.comments.filter((c) => c.id !== id) });
      },
    }),
    [revisions, branch],
  );
  return { commentList: list, problem, actions };
}

/** The file a definition is in, with the definition's line in view. */
function DefinitionPanel({
  revisions,
  side,
  target,
  onClose,
}: {
  revisions: ReviewRevisions;
  side: ReviewSide;
  target: ReviewDefinitionTarget;
  onClose: () => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  const path = target.path;
  const text = useLoad(
    path === null ? null : `${side}:${path}`,
    () => fetchReviewText(revisions, side, path ?? ""),
  );
  useEffect(() => {
    const parent = host.current;
    if (parent === null || text === null || text.state !== "ready" || path === null) return;
    const view = new EditorView({ doc: text.data, extensions: readOnlyExtensions(path), parent });
    const line = view.state.doc.line(Math.min(target.line + 1, view.state.doc.lines));
    view.dispatch({
      selection: { anchor: line.from + target.character },
      effects: EditorView.scrollIntoView(line.from, { y: "center" }),
    });
    return () => view.destroy();
  }, [text, path, target]);
  return (
    <section className="review-definition">
      <div className="review-definition-bar">
        <span>
          {path === null ? `${target.uri} (outside the checkout)` : `${path}:${target.line + 1} (${side} side)`}
        </span>
        <button type="button" onClick={onClose}>
          Close
        </button>
      </div>
      {text !== null && text.state === "error" ? <div className="empty error">{text.message}</div> : null}
      <div ref={host} className="review-definition-body" />
    </section>
  );
}

/** The branch has been validated and awaits your review, file by file: approve a
 * file's diff, or request changes to it with a note. A decision is for that
 * file's diff, so a new commit elsewhere keeps it and any change to the file
 * drops it. Approving the last file opens the PR (and posts it in Slack when
 * asked); "Approve all" approves each file's current diff. */
export function PersonalReviewBar({
  state,
  selected,
  onDone,
}: {
  state: PersonalReviewState;
  /** The file the Review view shows (``null``: none picked). */
  selected: string | null;
  onDone: () => void;
}) {
  const [note, setNote] = useState("");
  const [slack, setSlack] = useState(false);
  const [busy, setBusy] = useState<"approve" | "changes" | "all" | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const file = state.files.find((f) => f.path === selected) ?? null;
  const approved = state.files.filter((f) => f.state === "approved").length;
  const run = (kind: "approve" | "changes" | "all", send: Promise<void>): void => {
    setBusy(kind);
    setProblem(null);
    send
      .then(() => {
        setNote("");
        onDone();
      })
      .catch((failure: unknown) => setProblem(failure instanceof Error ? failure.message : String(failure)))
      .finally(() => setBusy(null));
  };
  const decide = (kind: "approve" | "changes", target: NonNullable<typeof file>): void =>
    run(
      kind,
      decideFile({
        id: state.id,
        path: target.path,
        diff_hash: target.diff_hash,
        state: kind === "approve" ? "approved" : "changes_requested",
        note,
        post_in_slack: slack,
      }),
    );
  return (
    <section className="review-verdict" aria-label="Personal review">
      <div className="review-verdict-head">
        <strong>Personal review</strong>
        <span className="muted">{` · ${approved} of ${state.files.length} files approved`}</span>
        {state.result !== null && (
          <span className="muted">
            {` · the validate run would ${state.result === "pass" ? "approve" : "ask for changes"}`}
            {state.summary ? `: ${state.summary}` : ""}
          </span>
        )}
      </div>
      {state.opening_pr ? (
        <div>Every file is approved: pushing the branch and opening its PR…</div>
      ) : (
        <>
          {file !== null && file.state !== "unreviewed" && (
            <div className="muted">
              {file.state === "approved" ? `${file.path}: approved.` : `${file.path}: changes requested: ${file.note || "(no note)"}`}
            </div>
          )}
          <textarea
            aria-label="Note"
            placeholder="A note (required to request changes to a file)"
            value={note}
            rows={2}
            onChange={(event) => setNote(event.target.value)}
          />
          <div className="review-verdict-actions">
            <button type="button" disabled={busy !== null || file === null} onClick={() => file && decide("approve", file)}>
              {busy === "approve" ? "Approving…" : file ? `Approve ${file.path}` : "Pick a file to approve"}
            </button>
            <button
              type="button"
              disabled={busy !== null || file === null || note.trim() === ""}
              onClick={() => file && decide("changes", file)}
            >
              {busy === "changes" ? "Requesting…" : "Request changes"}
            </button>
            <button
              type="button"
              disabled={busy !== null || state.files.length === 0}
              onClick={() =>
                run(
                  "all",
                  approveAllFiles({
                    id: state.id,
                    files: Object.fromEntries(state.files.map((f) => [f.path, f.diff_hash])),
                    note,
                    post_in_slack: slack,
                  }),
                )
              }
            >
              {busy === "all" ? "Approving…" : "Approve all"}
            </button>
            {state.can_post_in_slack && (
              <label>
                <input type="checkbox" checked={slack} onChange={(event) => setSlack(event.target.checked)} /> Post in Slack once
                it is open
              </label>
            )}
          </div>
        </>
      )}
      {(problem ?? state.notice) !== null && <div className="error">{problem ?? state.notice}</div>}
    </section>
  );
}

/** How many diffs the page asks the server for at once (it runs a few at a time itself). */
const CONCURRENT_DIFFS = 4;
/** Cards this far from the screen count as near: their diff is fetched and built. */
const NEAR_MARGIN = "1500px 0px";
/** The band of the screen (from its top) in which the card in it is the active one. */
/** A next file whose top is above this many pixels (under the top bar) is scrolled back into view. */
const NEXT_FILE_TOP = 90;
const ACTIVE_BAND = "-12% 0px -75% 0px";
/** How long the page holds on to a file the reader asked for while things above it settle. */
const PIN_MS = 3000;
const LAYOUT_KEY = "toolbelt.review.layout";
const COMMIT_ID = /^[0-9a-f]{40}$/;

/** A commit id is shown by its first characters. */
const shortRevision = (revision: string): string => (COMMIT_ID.test(revision) ? revision.slice(0, 8) : revision);

const VERDICT_GLYPH: Record<string, string> = { approved: "✓", changes_requested: "✎" };

function storedLayout(): ReviewLayout {
  return localStorage.getItem(LAYOUT_KEY) === "unified" ? "unified" : "split";
}

/** Which cards are near the screen, and which one is at its top: from two
 * observers over the cards' elements (handed over by ``register``). Without
 * IntersectionObserver every card counts as near. */
function useCardVisibility(order: readonly string[]) {
  const elements = useRef(new Map<string, HTMLElement>());
  const observers = useRef<{ near: IntersectionObserver; active: IntersectionObserver } | null>(null);
  const orderRef = useRef(order);
  const [near, setNear] = useState<ReadonlySet<string>>(new Set());
  const [active, setActive] = useState<string | null>(null);
  useEffect(() => {
    orderRef.current = order;
  });
  useEffect(() => {
    if (typeof IntersectionObserver === "undefined") {
      setNear(new Set(orderRef.current));
      return;
    }
    const inBand = new Set<string>();
    const pathOf = (entry: IntersectionObserverEntry) => (entry.target as HTMLElement).dataset.path as string;
    const nearObserver = new IntersectionObserver(
      (entries) =>
        setNear((previous) => {
          const next = new Set(previous);
          for (const entry of entries) {
            if (entry.isIntersecting) next.add(pathOf(entry));
            else next.delete(pathOf(entry));
          }
          return next;
        }),
      { rootMargin: NEAR_MARGIN },
    );
    const activeObserver = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          if (entry.isIntersecting) inBand.add(pathOf(entry));
          else inBand.delete(pathOf(entry));
        }
        const first = orderRef.current.find((path) => inBand.has(path));
        if (first !== undefined) setActive(first);
      },
      { rootMargin: ACTIVE_BAND },
    );
    observers.current = { near: nearObserver, active: activeObserver };
    for (const element of elements.current.values()) {
      nearObserver.observe(element);
      activeObserver.observe(element);
    }
    return () => {
      nearObserver.disconnect();
      activeObserver.disconnect();
      observers.current = null;
    };
  }, []);
  const register = useCallback((path: string, element: HTMLElement | null) => {
    const known = elements.current.get(path);
    if (known === element) return;
    if (known !== undefined) {
      observers.current?.near.unobserve(known);
      observers.current?.active.unobserve(known);
      elements.current.delete(path);
    }
    if (element !== null) {
      element.dataset.path = path;
      elements.current.set(path, element);
      observers.current?.near.observe(element);
      observers.current?.active.observe(element);
    }
  }, []);
  const scrollTo = useCallback((path: string) => elements.current.get(path)?.scrollIntoView({ block: "start" }), []);
  return { near, active, register, scrollTo };
}

export function ReviewPage({ counts }: { counts: Counts }) {
  const store = useAppStore();
  const { repo, base, head, file } = useApp((s) => s.view);
  const repoId = repo === "" ? null : Number(repo);
  const ready = repoId !== null && base !== "" && head !== "";
  const requested = useMemo<ReviewRevisions | null>(
    () => (ready ? { repo: repoId, base, head } : null),
    [ready, repoId, base, head],
  );
  const files = useLoad(
    requested === null ? null : `${requested.repo}|${base}|${head}`,
    () => fetchReviewFiles(requested as ReviewRevisions),
  );
  const listing = files !== null && files.state === "ready" ? files.data : null;
  // Everything after the list reads the commits the names were resolved to.
  const revisions = useMemo<ReviewRevisions | null>(
    () =>
      listing === null || repoId === null
        ? null
        : { repo: repoId, base: listing.old_commit, head: listing.new_commit },
    [listing, repoId],
  );
  const ordered = useMemo(() => (listing === null ? [] : treeFiles(buildTree(listing.files))), [listing]);
  const order = useMemo(() => ordered.map((f) => f.path), [ordered]);

  // What changed in each viewed file since it was viewed. The latest answer for a path is kept while a newer one loads.
  const sinceByPath = useRef(new Map<string, ReviewSinceViewed>());
  const [loader, setLoader] = useState<ReviewDiffLoader | null>(null);
  useEffect(() => {
    if (revisions === null || ordered.length === 0) return;
    const byPath = new Map(ordered.map((f) => [f.path, f] as const));
    const made = new ReviewDiffLoader((key, signal) => {
      const sinceKey = parseSinceKey(key);
      if (sinceKey === null) return fetchReviewFile(revisions, byPath.get(key) as ReviewChangedFile, fetch, signal);
      // A diff since the viewed revision names that commit as its old side.
      const since = sinceByPath.current.get(sinceKey.path);
      if (since === undefined || since.file === null || since.viewed_commit !== sinceKey.viewedCommit) {
        return Promise.reject(new Error(`${sinceKey.path} has no known change since it was acknowledged.`));
      }
      return fetchReviewFile({ ...revisions, base: sinceKey.viewedCommit }, since.file, fetch, signal);
    }, CONCURRENT_DIFFS);
    setLoader(made);
    return () => {
      made.dispose();
      setLoader(null);
    };
  }, [revisions, ordered]);

  const { near, active, register, scrollTo } = useCardVisibility(order);
  const [layout, setLayout] = useState<ReviewLayout>(storedLayout);
  const chooseLayout = (next: ReviewLayout): void => {
    localStorage.setItem(LAYOUT_KEY, next);
    setLayout(next);
  };
  const [diffMode, setDiffMode] = useState<DiffMode>(() => loadDiffMode(localStorage));
  const chooseDiffMode = (next: DiffMode): void => {
    saveDiffMode(localStorage, next);
    setDiffMode(next);
  };
  // Files whose diff is turned the other way from the page's mode (this page's session only).
  const [flipped, setFlipped] = useState<ReadonlySet<string>>(new Set());
  const flip = useCallback(
    (path: string) =>
      setFlipped((previous) => {
        const next = new Set(previous);
        if (!next.delete(path)) next.add(path);
        return next;
      }),
    [],
  );
  const [marks, setMarks] = useState<ViewedMarks>({});
  const [viewedAt, setViewedAt] = useState<ViewedRevisions>({});
  // The marks live on the server: read them again when they change (a mark made in another tab, the Branches tab's numbers follow the same ones).
  const viewedEvents = useApp((s) => s.reviewViewedEvents[`${repo}:${head}`] ?? 0);
  // Ticks sent and not yet answered: the page's own copy is the truth until they are.
  const marksInFlight = useRef(0);
  const [viewedProblem, setViewedProblem] = useState<string | null>(null);
  useEffect(() => {
    if (repoId === null) return;
    let current = true;
    const read = async (): Promise<void> => {
      // Marks an older page kept in this browser go to the server once.
      const legacy = legacyViewed(localStorage, repoId);
      if (legacy !== null) {
        await importViewed({ repo: repoId, marks: legacy, viewed_at: legacyViewedRevisions(localStorage, repoId) });
        forgetLegacyViewed(localStorage, repoId);
        forgetLegacyViewedRevisions(localStorage, repoId);
      }
      const state = await fetchViewedState(repoId, base, head);
      if (!current || marksInFlight.current > 0) return;
      setMarks(state.marks);
      setViewedAt(state.viewed_at);
    };
    read().catch((failure: unknown) => current && setViewedProblem(failure instanceof Error ? failure.message : String(failure)));
    return () => {
      current = false;
    };
  }, [repoId, base, head, viewedEvents]);
  const sinceRequests = useMemo(() => viewedSinceRequests(marks, viewedAt, ordered), [marks, viewedAt, ordered]);
  const [sinceViewed, setSinceViewed] = useState<ReadonlyMap<string, ReviewSinceViewed>>(new Map());
  const [sinceProblem, setSinceProblem] = useState<string | null>(null);
  // The marks are the branch's own: another branch starts with none until its are read.
  useEffect(() => {
    setMarks({});
    setViewedAt({});
    setSinceViewed(new Map());
    sinceByPath.current = new Map();
  }, [repoId, head]);
  const sinceKeyOfRequests = JSON.stringify(sinceRequests);
  useEffect(() => {
    if (revisions === null || sinceRequests.length === 0) return;
    let current = true;
    fetchSinceViewed(revisions.repo, revisions.base, revisions.head, sinceRequests)
      .then((answer) => {
        if (!current) return;
        const next = new Map(sinceByPath.current);
        for (const entry of answer.files) next.set(entry.path, entry);
        sinceByPath.current = next;
        setSinceViewed(next);
      })
      .catch((failure: unknown) => current && setSinceProblem(failure instanceof Error ? failure.message : String(failure)));
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [revisions, sinceKeyOfRequests]);
  const markViewed = useCallback(
    (changed: ReviewChangedFile, viewed: boolean) => {
      if (repoId === null) return;
      setMarks((previous) => setViewed(previous, changed, viewed));
      // The head the file was viewed at: later edits are diffed from it. Un-viewing forgets it.
      const commit = viewed && revisions !== null ? revisions.head : null;
      setViewedAt((previous) => setViewedRevision(previous, changed.path, commit));
      // Optimistic: the box is ticked now, the server keeps it (and tells the Branches tab).
      marksInFlight.current += 1;
      putViewed({ repo: repoId, head, file: changed, viewed, commit })
        .then(() => setViewedProblem(null))
        .catch((failure: unknown) => {
          setViewedProblem(failure instanceof Error ? failure.message : String(failure));
          // Put the server's marks back.
          return fetchViewedState(repoId, base, head).then((state) => {
            setMarks(state.marks);
            setViewedAt(state.viewed_at);
          });
        })
        .catch(() => undefined)
        .finally(() => {
          marksInFlight.current -= 1;
        });
      if (!viewed) return;
      // The card collapses and the page below it moves up: bring the next file
      // still to view back to the top, unless it is already on screen.
      const after = ordered.slice(ordered.findIndex((f) => f.path === changed.path) + 1);
      const next = after.find((f) => !isViewed(marks, f));
      if (next === undefined) return;
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          const top = document.querySelector(`[data-path="${CSS.escape(next.path)}"]`)?.getBoundingClientRect().top;
          if (top !== undefined && (top < NEXT_FILE_TOP || top > window.innerHeight * 0.8)) scrollTo(next.path);
        }),
      );
    },
    [repoId, base, head, revisions, ordered, marks, scrollTo],
  );
  // Marks every file Viewed in one request: no collapsing or scrolling, the files already viewed keep their marks.
  const approveAll = useCallback(async () => {
    if (repoId === null || revisions === null) return;
    marksInFlight.current += 1;
    try {
      await putAllViewed({ repo: repoId, head, files: ordered, commit: revisions.head });
      setViewedProblem(null);
      const state = await fetchViewedState(repoId, base, head);
      setMarks(state.marks);
      setViewedAt(state.viewed_at);
    } finally {
      marksInFlight.current -= 1;
    }
  }, [repoId, base, head, revisions, ordered]);
  const viewedPaths = useMemo(() => new Set(ordered.filter((f) => isViewed(marks, f)).map((f) => f.path)), [ordered, marks]);

  // Reload the personal review when the card's validation changes (a verdict
  // given elsewhere, the PR opening) as well as after an action here.
  const [verdicts, setVerdicts] = useState(0);
  const validation = useApp((s) => s.extras[`${repo}:${head}`]?.agent.validation);
  const headStatus = useApp((s) => s.statuses[`${repo}:${head}`]);
  const personal = useLoad(
    requested === null ? null : `personal|${repo}|${head}|${verdicts}|${JSON.stringify(validation ?? null)}`,
    () => fetchPersonalReview(Number(repo), head),
  );
  const reload = useCallback(() => setVerdicts((n) => n + 1), []);
  const verdictGlyphs = useMemo(
    () =>
      new Map(
        personal !== null && personal.state === "ready" && personal.data !== null
          ? personal.data.files.flatMap((f) => (VERDICT_GLYPH[f.state] ? [[f.path, VERDICT_GLYPH[f.state]] as const] : []))
          : [],
      ),
    [personal],
  );

  // Comments, the PR's threads, and the review's outcome from the server's events.
  const outcome = useApp((s) => s.reviewSubmits[`${repo}:${head}`]) ?? null;
  const commentEvents = useApp((s) => s.reviewCommentEvents[`${repo}:${head}`]) ?? 0;
  const { commentList, problem: listProblem, actions } = useReviewComments(
    revisions,
    head,
    `${outcome?.n ?? 0}|${commentEvents}|${headStatus?.load === "loaded" ? headStatus.pr : ""}|${verdicts}`,
  );
  const threads = useLoad(
    requested === null ? null : `threads|${repo}|${head}`,
    () => fetchReviewThreads(Number(repo), head),
  );
  const commentsByPath = useMemo(
    () => new Map(groupByPath(commentList?.comments ?? [], order).map((group) => [group.path, group.comments])),
    [commentList, order],
  );
  const threadsByPath = useMemo(() => {
    const found = new Map<string, ReviewThread[]>();
    if (threads !== null && threads.state === "ready") {
      for (const thread of threads.data.threads) found.set(thread.path, [...(found.get(thread.path) ?? []), thread]);
    }
    return found;
  }, [threads]);
  const [jump, setJump] = useState<ReviewJump | null>(null);

  const [definition, setDefinition] = useState<{ side: ReviewSide; target: ReviewDefinitionTarget } | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const onDefinition = useCallback((side: ReviewSide, target: ReviewDefinitionTarget) => {
    setProblem(null);
    setDefinition({ side, target });
  }, []);

  // Cards built on the way to a file are taller than the placeholders they replace
  // and push it down: the page stays on the file asked for until the reader scrolls.
  const body = useRef<HTMLDivElement>(null);
  const pinned = useRef<string | null>(null);
  useEffect(() => {
    const element = body.current;
    if (element === null) return;
    const unpin = () => {
      pinned.current = null;
    };
    const resized = new ResizeObserver(() => {
      if (pinned.current !== null) scrollTo(pinned.current);
    });
    resized.observe(element);
    for (const event of ["wheel", "touchstart", "keydown", "mousedown"]) window.addEventListener(event, unpin, { passive: true });
    return () => {
      resized.disconnect();
      for (const event of ["wheel", "touchstart", "keydown", "mousedown"]) window.removeEventListener(event, unpin);
    };
  }, [scrollTo, listing]);
  const goTo = useCallback(
    (path: string) => {
      pinned.current = path;
      scrollTo(path);
      setTimeout(() => {
        if (pinned.current === path) pinned.current = null;
      }, PIN_MS);
    },
    [scrollTo],
  );
  const jumpTo = (comment: ReviewComment): void => {
    goTo(comment.path);
    const target = {
      path: comment.path,
      side: comment.side === "file" ? ("new" as const) : comment.side,
      line: comment.side === "file" ? 1 : comment.start_line,
    };
    setJump(target);
    setTimeout(() => setJump((current) => (current === target ? null : current)), PIN_MS);
  };
  const open = (path: string): void => {
    setDefinition(null);
    setProblem(null);
    goTo(path);
    store.getState().setView({ ...store.getState().view, file: path });
  };
  // A link to a file (`file` in the page's address) scrolls to it once its card is there.
  const scrolledTo = useRef<string | null>(null);
  useEffect(() => {
    if (file !== "" && loader !== null && scrolledTo.current !== `${revisions?.head}|${file}`) {
      scrolledTo.current = `${revisions?.head}|${file}`;
      requestAnimationFrame(() => goTo(file));
    }
  }, [file, loader, revisions, goTo]);

  // The top bar wraps on a narrow window: the file headers and the tree stick below its real height.
  const topbar = useRef<HTMLDivElement>(null);
  const [barHeight, setBarHeight] = useState(0);
  useEffect(() => {
    const bar = topbar.current;
    if (bar === null) return;
    const observer = new ResizeObserver(() => setBarHeight(bar.offsetHeight));
    observer.observe(bar);
    return () => observer.disconnect();
  });
  // The answer holds only while the file is still marked at the commit it was asked about.
  const sinceFor = (changed: ReviewChangedFile): ReviewSinceViewed | undefined => {
    const answer = sinceViewed.get(changed.path);
    return answer !== undefined && answer.viewed_commit === viewedAt[changed.path] && marks[changed.path] !== changed.blob
      ? answer
      : undefined;
  };
  const total = ordered.length;
  const remaining = remainingLines(marks, ordered);
  return (
    <>
      <FilterBar counts={counts} />
      {personal !== null && personal.state === "ready" && personal.data !== null && (
        <PersonalReviewBar state={personal.data} selected={active ?? (file === "" ? null : file)} onDone={reload} />
      )}
      {!ready ? (
        <div className="empty">Pick a repo and give a base and a head revision to see what changed between them.</div>
      ) : files === null ? (
        <div className="empty">{`Listing the files changed between ${base} and ${head}…`}</div>
      ) : files.state === "error" ? (
        <div className="empty error">{files.message}</div>
      ) : (
        <div className="review" style={{ "--review-bar-h": `${barHeight}px` } as CSSProperties}>
          <div className="review-topbar" ref={topbar}>
            <span className="review-chip" title={`${base}...${head}`}>
              <span aria-hidden>⎇</span> {shortRevision(head)}
            </span>
            <span className="review-chip review-chip-range">{`${shortRevision(base)} … ${shortRevision(head)}`}</span>
            {headStatus?.load === "loaded" && headStatus.pr !== "none" && headStatus.pr_url !== null && (
              <a
                className="review-chip review-chip-pr"
                href={headStatus.pr_url}
                target="_blank"
                rel="noreferrer"
                title="Open the pull request on GitHub"
              >
                {`${headStatus.pr_number !== null ? `PR #${headStatus.pr_number}` : "PR"} · ${headStatus.pr}`}
              </a>
            )}
            <span className="review-topbar-spacer" />
            <ReviewProgressBar
              added={remaining.added}
              deleted={remaining.deleted}
              totalLines={remaining.totalLines}
              remainingLines={remaining.remainingLines}
            />
            <span className="review-viewed-count" aria-live="polite">{`${countViewed(marks, ordered)} / ${total} files acknowledged`}</span>
            <div
              className="review-layout"
              role="group"
              aria-label="Diff basis"
              title="Branch: every file against where the branch left its base. Since reviewed: a file you acknowledged and that changed since is diffed from the revision you acknowledged."
            >
              {(["branch", "since"] as const).map((choice) => (
                <button key={choice} type="button" aria-pressed={diffMode === choice} onClick={() => chooseDiffMode(choice)}>
                  {choice === "branch" ? "Branch" : "Since reviewed"}
                </button>
              ))}
            </div>
            <div className="review-layout" role="group" aria-label="Diff layout">
              {(["split", "unified"] as const).map((choice) => (
                <button key={choice} type="button" aria-pressed={layout === choice} onClick={() => chooseLayout(choice)}>
                  {choice === "split" ? "Split" : "Unified"}
                </button>
              ))}
            </div>
          </div>
          <ReviewFileTree
            files={ordered}
            active={active}
            viewedPaths={viewedPaths}
            verdicts={verdictGlyphs}
            onOpen={open}
          />
          <div className="review-body" ref={body}>
            <ReviewSummary
              commentList={commentList}
              order={order}
              outcome={outcome}
              inView={active ?? (file === "" ? null : file)}
              fileCount={ordered.length}
              onApproveAll={approveAll}
              onJump={jumpTo}
              onSubmit={(verdict: ReviewVerdict, summary, path) =>
                submitReview({
                  repo: Number(repo),
                  branch: head,
                  base: revisions?.base ?? "",
                  head: revisions?.head ?? "",
                  verdict,
                  summary,
                  path,
                })
              }
            />
            {problem !== null ? <div className="notice">{problem}</div> : null}
            {viewedProblem !== null ? <div className="notice">{`Could not save the acknowledged marks: ${viewedProblem}`}</div> : null}
            {sinceProblem !== null ? <div className="notice">{`Could not read what changed since acknowledged: ${sinceProblem}`}</div> : null}
            {listProblem !== null ? <div className="notice">{listProblem}</div> : null}
            {total === 0 ? <div className="empty">No changes.</div> : null}
            {loader !== null && revisions !== null
              ? ordered.map((changed) => (
                  <ReviewFileCard
                    key={changed.path}
                    file={changed}
                    revisions={revisions}
                    loader={loader}
                    layout={layout}
                    viewed={isViewed(marks, changed)}
                    since={sinceFor(changed)}
                    mode={diffMode}
                    flipped={flipped.has(changed.path)}
                    onFlip={flip}
                    near={near.has(changed.path)}
                    comments={commentsByPath.get(changed.path) ?? NO_COMMENTS}
                    threads={threadsByPath.get(changed.path) ?? NO_THREADS}
                    actions={actions}
                    jump={jump !== null && jump.path === changed.path ? jump : null}
                    onViewed={markViewed}
                    register={register}
                    onDefinition={onDefinition}
                    onError={setProblem}
                  />
                ))
              : null}
            {definition !== null && revisions !== null ? (
              <DefinitionPanel
                revisions={revisions}
                side={definition.side}
                target={definition.target}
                onClose={() => setDefinition(null)}
              />
            ) : null}
          </div>
        </div>
      )}
    </>
  );
}
