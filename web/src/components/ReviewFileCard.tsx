// One changed file of the review: a header (collapse, path,
// kind of change, lines, "Acknowledge") over the file's diff. The diff is fetched
// once the card is near the screen and the editor is built then, so a review of
// a hundred files costs what the few on screen cost.
import { MergeView, unifiedMergeView } from "@codemirror/merge";
import { EditorView } from "@codemirror/view";
import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import type { ReviewRevisions, ReviewSide } from "../api/client";
import type {
  ReviewChangedFile,
  ReviewComment,
  ReviewDefinitionTarget,
  ReviewFile,
  ReviewSinceViewed,
  ReviewThread,
} from "../api/generated";
import { buildChanges, wholeLines } from "../logic/diffChanges";
import { inlineItems, offLine } from "../logic/reviewComments";
import type { ReviewDiffLoader } from "../logic/reviewLoader";
import {
  type DiffMode,
  shortCommit,
  shownDiff,
  sinceKey,
} from "../logic/reviewSince";
import { CopyButton } from "./CopyButton";
import {
  lspExtensions,
  readOnlyExtensions,
  wholeLineMarks,
} from "./reviewEditor";
import {
  CommentCard,
  CommentForm,
  type CommentActions,
  ThreadCard,
} from "./ReviewComments";
import { commentEditor, scrollToLine, showItems } from "./reviewCommentWidgets";

export type ReviewLayout = "split" | "unified";

/** A line to bring into view (from the summary panel), on one side of a file. */
export interface ReviewJump {
  path: string;
  side: "old" | "new";
  line: number;
}

const KIND = {
  A: { label: "New file", tone: "added" },
  M: { label: "Modified", tone: "modified" },
  D: { label: "Deleted", tone: "deleted" },
  R: { label: "Renamed", tone: "renamed" },
} as const;

/** A card's height before its diff is in, so the page does not jump much when it is. */
const LINE_HEIGHT = 20;
const placeholderHeight = (file: ReviewChangedFile): number =>
  Math.min(60 + (file.added + file.deleted) * LINE_HEIGHT, 480);

const normalizeLineEndings = (text: string): string =>
  text.replace(/\r\n?/g, "\n");

/** difftastic's name for the file's language; a parse problem it reports after the name is a warning icon with the whole message on hover. */
function DifftasticLanguage({ language }: { language: string }) {
  const note = language.indexOf(" (");
  if (note === -1) return <span className="review-language">{language}</span>;
  return (
    <span className="review-language">
      {language.slice(0, note)}{" "}
      <span
        className="review-language-warning"
        role="img"
        aria-label="difftastic warning"
        title={`difftastic: ${language}`}
      >
        ⚠️
      </span>
    </span>
  );
}

export function DiffPane({
  revisions,
  diff,
  layout,
  comments,
  threads,
  actions,
  jump,
  oldSideComments,
  onDefinition,
  onError,
}: {
  revisions: ReviewRevisions;
  diff: ReviewFile;
  layout: ReviewLayout;
  comments: ReviewComment[];
  threads: ReviewThread[];
  actions: CommentActions;
  jump: ReviewJump | null;
  /** Whether the old side takes comments: it does not when it is an earlier revision of the file than the branch's base (a diff since viewed), because comments are kept against the base. */
  oldSideComments: boolean;
  onDefinition: (side: ReviewSide, target: ReviewDefinitionTarget) => void;
  onError: (message: string) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  // The editors, to update what they show under lines without building them again.
  const views = useRef<Partial<Record<ReviewSide, EditorView>>>({});
  const items = useMemo(
    () => ({
      old: oldSideComments ? inlineItems(comments, threads, "old") : [],
      new: inlineItems(comments, threads, "new"),
    }),
    [comments, threads, oldSideComments],
  );
  const latest = useRef({ items, actions });
  useEffect(() => {
    latest.current = { items, actions };
  });
  useEffect(() => {
    const parent = host.current;
    if (parent === null) return;
    const { old_text: a, new_text: b, difftastic } = diff;
    const oldPath = diff.old_path ?? diff.path;
    const lines = wholeLines(difftastic, a, b);
    const whole = { old: lines.old, new: lines.new };
    const extensions = (side: ReviewSide, path: string) => {
      const lsp =
        // Only files a configured language server handles have hover and definitions.
        diff.language_server === null
          ? []
          : lspExtensions({
              revisions,
              side,
              path,
              onDefinition: (t) => onDefinition(side, t),
              onError,
            });
      if (side === "old" && !oldSideComments)
        return [wholeLineMarks(whole[side]), readOnlyExtensions(path), lsp];
      const commenting = commentEditor({
        side,
        path: diff.path,
        oldPath: diff.old_path,
        items: latest.current.items[side],
        actions: () => latest.current.actions,
      });
      return [
        wholeLineMarks(whole[side]),
        readOnlyExtensions(path, commenting.onLineNumber),
        commenting.extension,
        lsp,
      ];
    };
    // CodeMirror passes its own "\n"-normalized copies of the texts to `override`.
    const diffConfig = {
      override: (x: string, y: string) =>
        x === normalizeLineEndings(a) && y === normalizeLineEndings(b)
          ? buildChanges(difftastic, a, b)
          : [],
    };
    const collapseUnchanged = { margin: 3, minSize: 4 };
    if (layout === "unified") {
      const view = new EditorView({
        doc: b,
        parent,
        extensions: [
          extensions("new", diff.path),
          unifiedMergeView({
            original: a,
            highlightChanges: true,
            gutter: true,
            mergeControls: false,
            diffConfig,
            collapseUnchanged,
          }),
        ],
      });
      views.current = { new: view };
      return () => {
        views.current = {};
        view.destroy();
      };
    }
    const view = new MergeView({
      a: { doc: a, extensions: extensions("old", oldPath) },
      b: { doc: b, extensions: extensions("new", diff.path) },
      parent,
      highlightChanges: true,
      gutter: true,
      collapseUnchanged,
      diffConfig,
    });
    views.current = { old: view.a, new: view.b };
    return () => {
      views.current = {};
      view.destroy();
    };
  }, [revisions, diff, layout, oldSideComments, onDefinition, onError]);
  useEffect(() => {
    for (const side of ["old", "new"] as const) {
      const view = views.current[side];
      if (view !== undefined && (side === "new" || oldSideComments))
        showItems(view, items[side]);
    }
  }, [items, oldSideComments]);
  useEffect(() => {
    const view = jump === null ? undefined : views.current[jump.side];
    if (jump !== null && view !== undefined) scrollToLine(view, jump.line);
  }, [jump, diff, layout]);
  return <div className="review-diff" ref={host} />;
}

export interface ReviewFileCardProps {
  file: ReviewChangedFile;
  revisions: ReviewRevisions;
  loader: ReviewDiffLoader;
  layout: ReviewLayout;
  viewed: boolean;
  /** What changed in the file since it was viewed (``undefined``: not known, or it was not viewed). */
  since: ReviewSinceViewed | undefined;
  /** Which diff every card shows, and whether this file's is turned the other way. */
  mode: DiffMode;
  flipped: boolean;
  onFlip: (path: string) => void;
  /** Whether the card is near the screen (its diff is wanted, its editor built). */
  near: boolean;
  /** The file's comments and the PR's threads on it. */
  comments: ReviewComment[];
  threads: ReviewThread[];
  actions: CommentActions;
  /** A line of this file to bring into view. */
  jump: ReviewJump | null;
  onViewed: (file: ReviewChangedFile, viewed: boolean) => void;
  /** Hands the card's element to the page (to scroll to it and to see which cards are near). */
  register: (path: string, element: HTMLElement | null) => void;
  onDefinition: (side: ReviewSide, target: ReviewDefinitionTarget) => void;
  onError: (message: string) => void;
}

export const ReviewFileCard = memo(function ReviewFileCard({
  file,
  revisions,
  loader,
  layout,
  viewed,
  since,
  mode,
  flipped,
  onFlip,
  near,
  comments,
  threads,
  actions,
  jump,
  onViewed,
  register,
  onDefinition,
  onError,
}: ReviewFileCardProps) {
  const [open, setOpen] = useState(!viewed);
  // A link to a line of this file (a comment in the summary) opens a collapsed card; so does un-viewing it.
  useEffect(() => {
    if (jump !== null) setOpen(true);
  }, [jump]);
  useEffect(() => {
    if (!viewed) setOpen(true);
  }, [viewed]);
  // A box to write a comment on the file as a whole.
  const [composing, setComposing] = useState(false);
  // Once the card has been near, its editor stays built.
  const [shown, setShown] = useState(false);
  const chosen = shownDiff(file, since, mode, flipped);
  const sinceViewed = chosen.viewedCommit !== null;
  const loadKey =
    chosen.viewedCommit === null
      ? file.path
      : sinceKey(file.path, chosen.viewedCommit);
  const load = useSyncExternalStore(
    loader.subscribe,
    () => loader.get(loadKey),
    () => loader.get(loadKey),
  );
  // Switching to the other diff of the file lets go of the one it showed.
  const lastKey = useRef(loadKey);
  useEffect(() => {
    if (lastKey.current !== loadKey) loader.unwant(lastKey.current);
    lastKey.current = loadKey;
  }, [loadKey, loader]);
  useEffect(() => {
    if (near) setShown(true);
    if (near && open && !file.binary) loader.want(loadKey);
    else loader.unwant(loadKey);
  }, [near, open, file.binary, loadKey, loader]);
  // The language server of the old side reads the revision the old side is.
  const diffRevisions = useMemo<ReviewRevisions>(
    () =>
      chosen.viewedCommit === null
        ? revisions
        : { ...revisions, base: chosen.viewedCommit },
    [revisions, chosen.viewedCommit],
  );
  const kind = KIND[chosen.file.status];
  const name =
    file.old_path === null ? file.path : `${file.old_path} → ${file.path}`;
  const unified = chosen.file.status === "A" || layout === "unified";
  // A diff since viewed has no comments on its old side, so those are listed on the card like the unified layout's.
  const listed = useMemo(
    () => offLine(comments, threads, unified || sinceViewed),
    [comments, threads, unified, sinceViewed],
  );
  return (
    <section
      className="review-card"
      data-viewed={viewed}
      ref={(element) => register(file.path, element)}
      aria-label={file.path}
    >
      <header className="review-card-head">
        <button
          type="button"
          className="review-chevron"
          aria-expanded={open}
          aria-label={open ? `Collapse ${file.path}` : `Expand ${file.path}`}
          onClick={() => setOpen(!open)}
        />
        <span className="review-card-path" title={name}>
          {name}
        </span>
        <CopyButton text={file.path} what="path" />
        <span className={`review-badge review-badge-${kind.tone}`}>
          {kind.label}
        </span>
        <span className="review-counts">
          {file.binary ? (
            "binary"
          ) : (
            <>
              <span className="review-added">{`+${chosen.file.added}`}</span>{" "}
              <span className="review-deleted">{`-${chosen.file.deleted}`}</span>
            </>
          )}
        </span>
        <span
          className="review-vs"
          data-since={sinceViewed}
          title={
            sinceViewed
              ? "The diff starts from the revision you acknowledged"
              : "The diff starts from where the branch left its base"
          }
        >
          {chosen.viewedCommit === null
            ? "vs base"
            : `vs acknowledged ${shortCommit(chosen.changedSince?.acknowledgedCommit ?? chosen.viewedCommit)}`}
        </span>
        <button
          type="button"
          className="review-comment-file"
          aria-expanded={composing}
          onClick={() => {
            setOpen(true);
            setComposing(!composing);
          }}
        >
          Comment on file
        </button>
        {load.state === "ready" && (
          <DifftasticLanguage language={load.data.difftastic.language} />
        )}
        <label className="review-viewed">
          <input
            type="checkbox"
            checked={viewed}
            onChange={(event) => {
              onViewed(file, event.target.checked);
              setOpen(!event.target.checked);
            }}
          />
          Acknowledge
        </label>
      </header>
      {(chosen.changedSince !== null || chosen.viewedGone) && (
        <div className="review-since" role="status">
          {chosen.changedSince !== null ? (
            <>
              <span>
                {`Changed since acknowledged · ${shortCommit(chosen.changedSince.acknowledgedCommit)}..${shortCommit(revisions.head)} (${chosen.changedSince.commits} ${chosen.changedSince.commits === 1 ? "commit" : "commits"})`}
              </span>
              <button type="button" onClick={() => onFlip(file.path)}>
                {sinceViewed
                  ? "Show branch diff"
                  : "Show diff since acknowledged"}
              </button>
            </>
          ) : (
            <span>
              Acknowledged revision no longer on the branch: showing the diff
              against the base.
            </span>
          )}
        </div>
      )}
      {open && (
        <div className="review-card-body">
          {(composing ||
            listed.comments.length > 0 ||
            listed.threads.length > 0) && (
            <div className="review-card-comments">
              {listed.threads.map((thread, index) => (
                <ThreadCard key={`thread-${index}`} thread={thread} />
              ))}
              {listed.comments.map((comment) => (
                <CommentCard
                  key={comment.id}
                  comment={comment}
                  actions={actions}
                />
              ))}
              {composing && (
                <CommentForm
                  placeholder={`Comment on ${file.path}`}
                  save="Comment"
                  saving="Sending…"
                  onSubmit={(body) =>
                    actions
                      .add({
                        path: file.path,
                        old_path: file.old_path,
                        side: "file",
                        start_line: 0,
                        end_line: 0,
                        body,
                      })
                      .then(() => setComposing(false))
                  }
                  onCancel={() => setComposing(false)}
                />
              )}
            </div>
          )}
          {file.binary ? (
            <div className="review-note">Binary file not shown.</div>
          ) : load.state === "error" ? (
            <div className="review-note error">
              {load.message}{" "}
              <button type="button" onClick={() => loader.retry(file.path)}>
                Retry
              </button>
            </div>
          ) : load.state === "ready" && shown ? (
            <>
              {load.data.difftastic.language === "Text" && (
                <div className="review-note">
                  Line diff: no syntax tree for this language.
                </div>
              )}
              {/* A new file has nothing to compare against: one full-width pane, not an empty half. */}
              <DiffPane
                revisions={diffRevisions}
                diff={load.data}
                layout={unified ? "unified" : layout}
                comments={comments}
                threads={threads}
                actions={actions}
                jump={jump}
                oldSideComments={!sinceViewed}
                onDefinition={onDefinition}
                onError={onError}
              />
            </>
          ) : (
            <div
              className="review-note"
              style={{ minHeight: placeholderHeight(file) }}
            >
              {load.state === "idle" ? "" : "Loading…"}
            </div>
          )}
        </div>
      )}
    </section>
  );
});
