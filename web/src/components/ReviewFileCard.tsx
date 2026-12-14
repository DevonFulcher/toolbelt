// One changed file of the review, as Crit shows it: a header (collapse, path,
// kind of change, lines, "Viewed") over the file's diff. The diff is fetched
// once the card is near the screen and the editor is built then, so a review of
// a hundred files costs what the few on screen cost.
import { MergeView, unifiedMergeView } from "@codemirror/merge";
import { EditorView } from "@codemirror/view";
import { memo, useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { ReviewRevisions, ReviewSide } from "../api/client";
import type { ReviewChangedFile, ReviewDefinitionTarget, ReviewFile } from "../api/generated";
import { buildChanges } from "../logic/diffChanges";
import type { ReviewDiffLoader } from "../logic/reviewLoader";
import { CopyButton } from "./CopyButton";
import { lspExtensions, readOnlyExtensions } from "./reviewEditor";

export type ReviewLayout = "split" | "unified";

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

const normalizeLineEndings = (text: string): string => text.replace(/\r\n?/g, "\n");

export function DiffPane({
  revisions,
  diff,
  layout,
  onDefinition,
  onError,
}: {
  revisions: ReviewRevisions;
  diff: ReviewFile;
  layout: ReviewLayout;
  onDefinition: (side: ReviewSide, target: ReviewDefinitionTarget) => void;
  onError: (message: string) => void;
}) {
  const host = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const parent = host.current;
    if (parent === null) return;
    const { old_text: a, new_text: b, difftastic } = diff;
    const oldPath = diff.old_path ?? diff.path;
    const extensions = (side: ReviewSide, path: string) => [
      readOnlyExtensions(path),
      // Only files a configured language server handles have hover and definitions.
      diff.language_server === null
        ? []
        : lspExtensions({ revisions, side, path, onDefinition: (t) => onDefinition(side, t), onError }),
    ];
    // CodeMirror passes its own "\n"-normalized copies of the texts to `override`.
    const diffConfig = {
      override: (x: string, y: string) =>
        x === normalizeLineEndings(a) && y === normalizeLineEndings(b) ? buildChanges(difftastic, a, b) : [],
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
      return () => view.destroy();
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
    return () => view.destroy();
  }, [revisions, diff, layout, onDefinition, onError]);
  return <div className="review-diff" ref={host} />;
}

export interface ReviewFileCardProps {
  file: ReviewChangedFile;
  revisions: ReviewRevisions;
  loader: ReviewDiffLoader;
  layout: ReviewLayout;
  viewed: boolean;
  /** Whether the card is near the screen (its diff is wanted, its editor built). */
  near: boolean;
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
  near,
  onViewed,
  register,
  onDefinition,
  onError,
}: ReviewFileCardProps) {
  const [open, setOpen] = useState(!viewed);
  // Once the card has been near, its editor stays built.
  const [shown, setShown] = useState(false);
  const load = useSyncExternalStore(
    loader.subscribe,
    () => loader.get(file.path),
    () => loader.get(file.path),
  );
  useEffect(() => {
    if (near) setShown(true);
    if (near && open && !file.binary) loader.want(file.path);
    else loader.unwant(file.path);
  }, [near, open, file.binary, file.path, loader]);
  const kind = KIND[file.status];
  const name = file.old_path === null ? file.path : `${file.old_path} → ${file.path}`;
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
        <span className={`review-badge review-badge-${kind.tone}`}>{kind.label}</span>
        <span className="review-counts">
          {file.binary ? (
            "binary"
          ) : (
            <>
              <span className="review-added">{`+${file.added}`}</span> <span className="review-deleted">{`-${file.deleted}`}</span>
            </>
          )}
        </span>
        {load.state === "ready" && <span className="review-language">{load.data.difftastic.language}</span>}
        <label className="review-viewed">
          <input
            type="checkbox"
            checked={viewed}
            onChange={(event) => {
              onViewed(file, event.target.checked);
              setOpen(!event.target.checked);
            }}
          />
          Viewed
        </label>
      </header>
      {open && (
        <div className="review-card-body">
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
                <div className="review-note">Line diff: no syntax tree for this language.</div>
              )}
              {/* A new file has nothing to compare against: one full-width pane, not an empty half. */}
              <DiffPane
                revisions={revisions}
                diff={load.data}
                layout={file.status === "A" ? "unified" : layout}
                onDefinition={onDefinition}
                onError={onError}
              />
            </>
          ) : (
            <div className="review-note" style={{ minHeight: placeholderHeight(file) }}>
              {load.state === "idle" ? "" : "Loading…"}
            </div>
          )}
        </div>
      )}
    </section>
  );
});
