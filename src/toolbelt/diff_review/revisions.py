"""Git access for the diff review: the files that changed between two
revisions, and a file's text on either side."""

import hashlib
import os
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Literal, assert_never

from toolbelt import logged_process
from toolbelt.ui import api_models as api


class RevisionError(Exception):
    """A revision or path git does not know (shown to the user as is)."""


#: Where ``RevisionPair.since_viewed`` keeps the commits it makes.
SINCE_REF_PREFIX = "refs/toolbelt/since/"


class Side(Enum):
    OLD = "old"
    NEW = "new"


def _git(repo: Path, *args: str) -> bytes:
    try:
        result = logged_process.run(
            ["git", "-C", str(repo), *args], capture_output=True, check=True
        )
    except subprocess.CalledProcessError as err:
        raise RevisionError(err.stderr.decode(errors="replace").strip()) from err
    stdout: bytes = result.stdout
    return stdout


def has_since_ref(repo: Path, commit: str) -> bool:
    """Whether ``commit`` is one that ``RevisionPair.since_viewed`` made."""
    try:
        _git(repo, "rev-parse", "--verify", "--quiet", f"{SINCE_REF_PREFIX}{commit}")
    except RevisionError:
        return False
    return True


def has_origin_branch(repo: Path, name: str) -> bool:
    """Whether git has ``origin/<name>`` (a remote-tracking branch)."""
    try:
        _git(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{name}")
    except RevisionError:
        return False
    return True


def _known_revision(repo: Path, ref: str, *, prefer_origin: bool = False) -> str:
    if not ref or ref.startswith("-"):
        raise RevisionError(f"not a revision: {ref!r}")
    candidates = (f"origin/{ref}", ref) if prefer_origin else (ref, f"origin/{ref}")
    for candidate in candidates:
        try:
            _git(repo, "rev-parse", "--verify", "--quiet", f"{candidate}^{{commit}}")
        except RevisionError:
            continue
        return candidate
    raise RevisionError(
        f"{ref!r} is not a branch, tag or commit in {repo.name}, and there is no "
        f"origin/{ref} either: git does not have it (fetch it, or pick another revision)"
    )


@dataclass(frozen=True)
class FileDiff:
    """One changed file of ``base...head`` and a hash of its own diff: the
    same while that file's patch is, whatever else changes (see
    ``RevisionPair.file_diffs``)."""

    path: str
    #: Where a renamed file was (``None``: it was not renamed).
    old_path: str | None
    status: str
    diff_hash: str


@dataclass(frozen=True)
class RevisionPair:
    """``base...head``: the old side is where ``head`` forked from ``base``
    (what ``git diff base...head`` compares against), the new side is
    ``head``."""

    repo: Path
    base: str
    head: str
    #: ``base`` is the old side itself, not a branch to fork ``head`` from: a
    #: commit made by ``_acknowledged_with_base`` (see ``since_viewed``).
    exact_base: bool = False

    def __post_init__(self) -> None:
        # A leading dash would be read by git as an option.
        for ref in (self.base, self.head):
            if not ref or ref.startswith("-"):
                raise RevisionError(f"not a revision: {ref!r}")

    @classmethod
    def resolve(
        cls, repo: Path, *, base: str, head: str, base_is_trunk: bool = False
    ) -> RevisionPair:
        """The pair for two names a user gave: each is a branch, tag or commit
        of the repo, or else the branch of that name on ``origin`` (a tracked
        branch is often only there). A trunk ``base`` (``main``: not a tracked
        branch, so nothing advances the local one) is ``origin/<base>`` when git
        has it, so the diff agrees with GitHub's."""
        return cls(
            repo,
            _known_revision(repo, base, prefer_origin=base_is_trunk),
            _known_revision(repo, head),
        )

    @property
    def _range(self) -> str:
        return (
            f"{self.base}..{self.head}"
            if self.exact_base
            else f"{self.base}...{self.head}"
        )

    def commit(self, side: Side) -> str:
        match side:
            case Side.OLD if self.exact_base:
                return self.base
            case Side.OLD:
                out = _git(self.repo, "merge-base", self.base, self.head)
            case Side.NEW:
                out = _git(self.repo, "rev-parse", "--verify", self.head)
            case _:
                assert_never(side)
        return out.decode().strip()

    def commits(self) -> tuple[str, str]:
        """The old and the new side's commit ids."""
        return self.commit(Side.OLD), self.commit(Side.NEW)

    def changed_files(self) -> list[api.ReviewChangedFile]:
        """The changed files with their line counts. ``blob`` identifies the
        file's old and new contents, so it is the same while the file's diff is,
        and the line counts come from a second ``git diff`` run alongside."""
        with ThreadPoolExecutor(max_workers=2) as pool:
            raw = pool.submit(self._diff_records, "--raw", "--abbrev=40")
            counts = pool.submit(self._diff_records, "--numstat")
            raw_records = raw.result()
            count_records = counts.result()
        # numstat: "<added>\t<deleted>\t<path>", or for a rename the path is
        # empty and the old and new path are the next two records.
        lines: dict[str, tuple[int, int, bool]] = {}
        records = iter(count_records)
        for record in records:
            added_text, deleted_text, path = record.split("\t", 2)
            if path == "":
                next(records)
                path = next(records)
            binary = added_text == "-"
            lines[path] = (
                0 if binary else int(added_text),
                0 if binary else int(deleted_text),
                binary,
            )
        files: list[api.ReviewChangedFile] = []
        records = iter(raw_records)
        for record in records:
            # raw: ":<old mode> <new mode> <old blob> <new blob> <status>"
            _, _, old_blob, new_blob, status = record.removeprefix(":").split(" ")
            old_path: str | None = None
            kind = status[0]
            if kind in ("R", "C"):
                old_path = next(records)
            path = next(records)
            added, deleted, binary = lines.get(path, (0, 0, False))
            match kind:
                case "R" | "C":
                    change: Literal["A", "M", "D", "R"] = "R"
                case "A" | "D":
                    change = kind
                case _:
                    change = "M"
            files.append(
                api.ReviewChangedFile(
                    status=change,
                    path=path,
                    old_path=old_path,
                    added=added,
                    deleted=deleted,
                    binary=binary,
                    blob=f"{old_blob[:12]}:{new_blob[:12]}",
                )
            )
        return files

    def _diff_records(self, *format_args: str) -> list[str]:
        out = _git(
            self.repo,
            "diff",
            *format_args,
            "-M",
            "-z",
            self._range,
        )
        return [f for f in out.decode(errors="replace").split("\0") if f]

    def file_diffs(self) -> list[FileDiff]:
        """Each changed file with the hash of its diff. The hash covers what the
        file's patch does (``git patch-id --stable``: not line numbers, not the
        commit, not the blobs' ids) and the file's identity (status and paths,
        since a pure rename has an empty patch), so it is unchanged by a new
        commit elsewhere or a rebase onto a moved parent that leaves the file's
        diff as it was, and changes with any edit to that diff. A rename is one
        file, as git's rename detection says."""
        found: list[FileDiff] = []
        for changed in self.changed_files():
            paths = [changed.path]
            if changed.old_path is not None:
                paths.insert(0, changed.old_path)
            patch = _git(self.repo, "diff", "-M", self._range, "--", *paths)
            try:
                result = logged_process.run(
                    ["git", "-C", str(self.repo), "patch-id", "--stable"],
                    input=patch,
                    capture_output=True,
                    check=True,
                )
            except subprocess.CalledProcessError as err:
                raise RevisionError(
                    err.stderr.decode(errors="replace").strip()
                ) from err
            patch_id = result.stdout.decode().split(" ", 1)[0]
            identity = "\0".join(
                [changed.status, changed.old_path or "", changed.path, patch_id]
            )
            found.append(
                FileDiff(
                    path=changed.path,
                    old_path=changed.old_path,
                    status=changed.status,
                    diff_hash=hashlib.sha256(identity.encode()).hexdigest()[:16],
                )
            )
        return found

    def since_viewed(
        self, paths: list[str], trunk: str | None = None
    ) -> list[api.ReviewSinceViewed]:
        """For a pair whose ``base`` is the commit the ``paths`` were viewed at
        and whose ``head`` is the review's head: what changed in each since.
        ``base`` must be an ancestor of ``head``; when it is not (a rebase or
        force-push rewrote it) or git no longer has it, there is nothing to
        diff against.

        ``trunk`` is the branch the review compares with. What ``head`` took
        from it since the viewing (a merge of ``main`` into the branch) is
        someone else's code, so the old side is the viewed commit with that
        merged in (``_acknowledged_with_base``): the diff is then only what the
        branch's own commits changed."""
        try:
            ancestor = self.commit(Side.OLD) == self.base
        except RevisionError:
            ancestor = False
        if not ancestor:
            return [
                api.ReviewSinceViewed(
                    path=path,
                    viewed_commit=self.base,
                    acknowledged_commit=self.base,
                    state="gone",
                    commits=0,
                    file=None,
                )
                for path in paths
            ]
        taken = self._trunk_in_head(trunk) if trunk is not None else None
        old = (
            RevisionPair(self.repo, self.base, self.head)
            if taken is None
            else RevisionPair(
                self.repo,
                self._acknowledged_with_base(taken),
                self.head,
                exact_base=True,
            )
        )
        changed = {file.path: file for file in old.changed_files()}
        found: list[api.ReviewSinceViewed] = []
        for path in paths:
            file = changed.get(path)
            found.append(
                api.ReviewSinceViewed(
                    path=path,
                    viewed_commit=old.base,
                    acknowledged_commit=self.base,
                    state="unchanged" if file is None else "changed",
                    commits=0 if file is None else old._commits_touching(path),
                    file=file,
                )
            )
        return found

    def _trunk_in_head(self, trunk: str) -> str | None:
        """The latest commit of ``trunk`` that ``head`` contains and the viewed
        commit does not (``None``: there is none, so nothing was merged in)."""
        taken = _git(self.repo, "merge-base", trunk, self.head).decode().strip()
        if _git(self.repo, "merge-base", taken, self.base).decode().strip() == taken:
            return None
        return taken

    def _tree_with_viewed_files(self, tree: str, paths: list[str]) -> str:
        """``tree`` with ``paths`` as the viewed commit has them."""
        with tempfile.TemporaryDirectory() as directory:
            environment = {**os.environ, "GIT_INDEX_FILE": f"{directory}/index"}

            def run(*args: str, stdin: bytes | None = None) -> bytes:
                done = logged_process.run(
                    ["git", "-C", str(self.repo), *args],
                    input=stdin,
                    capture_output=True,
                    check=True,
                    env=environment,
                )
                out: bytes = done.stdout
                return out

            run("read-tree", tree)
            for path in paths:
                listed = run("ls-tree", "-z", self.base, "--", path)
                if listed:
                    meta, _ = listed.split(b"\t", 1)
                    mode, _, oid = meta.decode().split(" ")
                    run("update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
                else:
                    run("update-index", "--force-remove", "--", path)
            return run("write-tree").decode().strip()

    def _acknowledged_with_base(self, taken: str) -> str:
        """The viewed commit with ``taken`` merged into it, as a commit that
        git keeps under ``refs/toolbelt/since/``. It is the same commit for the
        same inputs. A file the merge conflicts in stays as it was viewed, so
        its diff still carries what came from the base branch."""
        merged = logged_process.run(
            [
                "git",
                "-C",
                str(self.repo),
                "merge-tree",
                "--write-tree",
                "--name-only",
                "-z",
                self.base,
                taken,
            ],
            capture_output=True,
            check=False,
        )
        if merged.returncode not in (0, 1):
            raise RevisionError(merged.stderr.decode(errors="replace").strip())
        tree, *rest = merged.stdout.decode(errors="replace").split("\0")
        conflicted = rest[: rest.index("")] if "" in rest else []
        if conflicted:
            tree = self._tree_with_viewed_files(tree, conflicted)
        environment = {
            name: value
            for who in ("AUTHOR", "COMMITTER")
            for name, value in (
                (f"GIT_{who}_NAME", "toolbelt"),
                (f"GIT_{who}_EMAIL", "toolbelt@localhost"),
                (f"GIT_{who}_DATE", "2000-01-01T00:00:00+00:00"),
            )
        }
        result = logged_process.run(
            [
                "git",
                "-C",
                str(self.repo),
                "commit-tree",
                tree,
                "-p",
                self.base,
                "-p",
                taken,
                "-m",
                "the acknowledged commit with the base branch merged in",
            ],
            capture_output=True,
            check=True,
            env={**os.environ, **environment},
        )
        commit = result.stdout.decode().strip()
        _git(self.repo, "update-ref", f"{SINCE_REF_PREFIX}{commit}", commit)
        return commit

    def _commits_touching(self, path: str) -> int:
        """Commits of the range that touch ``path``. With ``exact_base`` the
        merges are not counted: the one that took the base branch in is not the
        branch's own change."""
        merges = ["--no-merges"] if self.exact_base else []
        out = _git(
            self.repo,
            "rev-list",
            "--count",
            *merges,
            f"{self._range.replace('...', '..')}",
            "--",
            path,
        )
        return int(out.decode().strip())

    def text(self, side: Side, path: str) -> str:
        return self.text_at(self.commit(side), path)

    def text_at(self, commit: str, path: str) -> str:
        """``path`` as ``commit`` has it."""
        out = _git(self.repo, "show", f"{commit}:{path}")
        return out.decode(errors="replace")
