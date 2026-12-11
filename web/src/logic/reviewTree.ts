// The review's file tree: the changed files nested by directory, as Crit shows
// them. A directory with one directory inside it and nothing else is shown as
// one row ("src/toolbelt"), and directories list before files.
import type { ReviewChangedFile } from "../api/generated";

export interface TreeFile {
  kind: "file";
  /** The last part of the path. */
  name: string;
  file: ReviewChangedFile;
}

export interface TreeFolder {
  kind: "folder";
  /** Its path from the root (a joined one for a collapsed chain): unique, so it keys the open state. */
  path: string;
  /** What the row says: one directory name, or several joined with "/". */
  name: string;
  children: TreeNode[];
  added: number;
  deleted: number;
  fileCount: number;
}

export type TreeNode = TreeFile | TreeFolder;

interface Draft {
  name: string;
  folders: Map<string, Draft>;
  files: TreeFile[];
}

const compareNames = (a: string, b: string): number => a.localeCompare(b, "en", { numeric: true });

function finish(draft: Draft, path: string): TreeFolder {
  const folders = [...draft.folders.values()]
    .sort((a, b) => compareNames(a.name, b.name))
    .map((child) => finish(child, path === "" ? child.name : `${path}/${child.name}`));
  const files = [...draft.files].sort((a, b) => compareNames(a.name, b.name));
  const children: TreeNode[] = [...folders, ...files];
  let added = 0;
  let deleted = 0;
  let fileCount = 0;
  for (const child of children) {
    if (child.kind === "file") {
      added += child.file.added;
      deleted += child.file.deleted;
      fileCount += 1;
    } else {
      added += child.added;
      deleted += child.deleted;
      fileCount += child.fileCount;
    }
  }
  return { kind: "folder", path, name: draft.name, children, added, deleted, fileCount };
}

/** A folder holding only one folder is merged with it: "a" > "b" reads "a/b". */
function collapseChains(folder: TreeFolder): TreeFolder {
  let current = folder;
  while (current.children.length === 1 && current.children[0].kind === "folder") {
    const only = current.children[0];
    current = { ...only, name: `${current.name}/${only.name}` };
  }
  return { ...current, children: current.children.map((c) => (c.kind === "folder" ? collapseChains(c) : c)) };
}

/** The root folder (its own name is empty); its children are the tree's rows. */
export function buildTree(files: readonly ReviewChangedFile[]): TreeFolder {
  const root: Draft = { name: "", folders: new Map(), files: [] };
  for (const file of files) {
    const parts = file.path.split("/");
    const name = parts.pop() as string;
    let folder = root;
    for (const part of parts) {
      let next = folder.folders.get(part);
      if (next === undefined) {
        next = { name: part, folders: new Map(), files: [] };
        folder.folders.set(part, next);
      }
      folder = next;
    }
    folder.files.push({ kind: "file", name, file });
  }
  const done = finish(root, "");
  return { ...done, children: done.children.map((c) => (c.kind === "folder" ? collapseChains(c) : c)) };
}

/** The files in the order the tree lists them (the order the diffs follow). */
export function treeFiles(node: TreeFolder): ReviewChangedFile[] {
  return node.children.flatMap((child) => (child.kind === "file" ? [child.file] : treeFiles(child)));
}

/** Every folder's path, for "collapse all". */
export function folderPaths(node: TreeFolder): string[] {
  return node.children.flatMap((child) => (child.kind === "folder" ? [child.path, ...folderPaths(child)] : []));
}
