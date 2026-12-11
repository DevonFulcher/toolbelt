import { describe, expect, test } from "vitest";
import type { ReviewChangedFile } from "../api/generated";
import { buildTree, folderPaths, treeFiles, type TreeFolder } from "./reviewTree";

const changed = (path: string, added = 1, deleted = 0): ReviewChangedFile => ({
  path,
  old_path: null,
  status: "M",
  added,
  deleted,
  binary: false,
  blob: "x:y",
});

const names = (folder: TreeFolder): string[] => folder.children.map((c) => (c.kind === "folder" ? `${c.name}/` : c.name));

describe("buildTree", () => {
  test("lists directories before files, each in name order", () => {
    const tree = buildTree([changed("z.md"), changed("src/b.py"), changed("a.md"), changed("src/a.py"), changed("docs/x.md")]);

    expect(names(tree)).toEqual(["docs/", "src/", "a.md", "z.md"]);
    expect(names(tree.children[1] as TreeFolder)).toEqual(["a.py", "b.py"]);
  });

  test("a directory holding only a directory is one row", () => {
    const tree = buildTree([changed("src/toolbelt/ui/a.py"), changed("src/toolbelt/ui/b.py")]);

    expect(names(tree)).toEqual(["src/toolbelt/ui/"]);
    expect((tree.children[0] as TreeFolder).path).toBe("src/toolbelt/ui");
  });

  test("a chain stops where a directory has files or several directories", () => {
    const tree = buildTree([changed("src/a/x.py"), changed("src/b/y.py"), changed("src/z.py")]);
    const src = tree.children[0] as TreeFolder;

    expect(src.name).toBe("src");
    expect(names(src)).toEqual(["a/", "b/", "z.py"]);
  });

  test("a folder totals its files' lines and count", () => {
    const tree = buildTree([changed("d/a.py", 3, 1), changed("d/sub/b.py", 4, 2)]);
    const folder = tree.children[0] as TreeFolder;

    expect([folder.added, folder.deleted, folder.fileCount]).toEqual([7, 3, 2]);
    expect([tree.added, tree.deleted, tree.fileCount]).toEqual([7, 3, 2]);
  });

  test("the files come in the order the tree shows them, and every folder has a path", () => {
    const tree = buildTree([changed("b.md"), changed("src/a/x.py"), changed("src/b/y.py"), changed("a.md")]);

    expect(treeFiles(tree).map((f) => f.path)).toEqual(["src/a/x.py", "src/b/y.py", "a.md", "b.md"]);
    expect(folderPaths(tree)).toEqual(["src", "src/a", "src/b"]);
  });
});
