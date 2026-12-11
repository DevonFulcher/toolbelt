// The review's file tree, as Crit's sidebar: the changed files nested by
// directory, a mark for the file in view, the lines each adds and removes, and
// a check on the viewed ones.
import { useMemo, useState } from "react";
import type { ReviewChangedFile } from "../api/generated";
import { buildTree, folderPaths, type TreeFolder, type TreeNode } from "../logic/reviewTree";

const STATUS_TITLE = { A: "Added", M: "Modified", D: "Deleted", R: "Renamed" } as const;

const Lines = ({ added, deleted }: { added: number; deleted: number }) => (
  <span className="review-tree-lines">
    <span className="review-added">{`+${added}`}</span> <span className="review-deleted">{`-${deleted}`}</span>
  </span>
);

export function ReviewFileTree({
  files,
  active,
  viewedPaths,
  verdicts,
  onOpen,
}: {
  files: readonly ReviewChangedFile[];
  /** The file whose card is in view. */
  active: string | null;
  viewedPaths: ReadonlySet<string>;
  /** A glyph after a file's name (its personal review verdict). */
  verdicts: ReadonlyMap<string, string>;
  onOpen: (path: string) => void;
}) {
  const tree = useMemo(() => buildTree(files), [files]);
  const [closed, setClosed] = useState<ReadonlySet<string>>(new Set());
  const toggle = (path: string): void => {
    const next = new Set(closed);
    if (!next.delete(path)) next.add(path);
    setClosed(next);
  };
  const allClosed = closed.size > 0;
  const row = (node: TreeNode, depth: number): React.ReactNode => {
    const indent = { paddingLeft: `${8 + depth * 14}px` };
    if (node.kind === "folder") {
      const isClosed = closed.has(node.path);
      return (
        <li key={`d:${node.path}`}>
          <button
            type="button"
            className="review-tree-row review-tree-folder"
            style={indent}
            aria-expanded={!isClosed}
            title={node.path}
            onClick={() => toggle(node.path)}
          >
            <span className={`review-tree-caret${isClosed ? " closed" : ""}`} aria-hidden />
            <span className="review-tree-name">{node.name}</span>
          </button>
          {!isClosed && <ul>{node.children.map((child) => row(child, depth + 1))}</ul>}
        </li>
      );
    }
    const file = node.file;
    const verdict = verdicts.get(file.path);
    return (
      <li key={`f:${file.path}`}>
        <button
          type="button"
          className="review-tree-row"
          style={indent}
          aria-current={file.path === active ? "true" : undefined}
          title={`${STATUS_TITLE[file.status]}: ${file.old_path === null ? file.path : `${file.old_path} → ${file.path}`}`}
          onClick={() => onOpen(file.path)}
        >
          <span className={`review-status review-status-${file.status}`}>{file.status}</span>
          <span className="review-tree-name">{node.name}</span>
          {verdict ? <span className="review-tree-verdict">{verdict}</span> : null}
          {viewedPaths.has(file.path) ? <span className="review-tree-viewed" title="Viewed">✓</span> : null}
          <Lines added={file.added} deleted={file.deleted} />
        </button>
      </li>
    );
  };
  return (
    <nav className="review-tree" aria-label="Changed files">
      <div className="review-tree-head">
        <span>FILES</span>
        <span className="review-tree-count">{tree.fileCount}</span>
        <Lines added={tree.added} deleted={tree.deleted} />
        <button
          type="button"
          className="review-tree-toggle"
          title={allClosed ? "Expand all folders" : "Collapse all folders"}
          aria-label={allClosed ? "Expand all folders" : "Collapse all folders"}
          onClick={() => setClosed(allClosed ? new Set() : new Set(folderPaths(tree)))}
        >
          {allClosed ? "⊞" : "⊟"}
        </button>
      </div>
      <ul className="review-tree-root">{(tree as TreeFolder).children.map((child) => row(child, 0))}</ul>
      {files.length === 0 && <div className="empty">No changes.</div>}
    </nav>
  );
}
