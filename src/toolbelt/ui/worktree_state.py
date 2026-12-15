"""What git says about each tracked branch's worktree: an operation stopped in
the middle (merge, rebase, ...), the files changed and not committed, and the
distance from the upstream branch. It says nothing about who holds the
worktree (that is the claims) and is shown on its own.

``WorktreeStateFeed`` reads ``git status --porcelain=v2 --branch`` and git's
operation markers in each worktree every ``interval`` seconds while a page is
open.
"""

import asyncio
import logging
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from toolbelt.git.stack.worktree import worktree_paths
from toolbelt.ui import api_models as api
from toolbelt.ui.behind_base import GitRunner, run_git
from toolbelt.ui.live_status import EventHub

_log = logging.getLogger(__name__)

type BranchKey = tuple[int, str]

#: Seconds between reads, while a page is open.
DEFAULT_INTERVAL_SECONDS = 15.0

#: The files inside git's directory that say an operation is in progress, and
#: the operation each says. ``rebase-apply`` is a rebase or an ``am``: see
#: ``_operation``.
_MARKERS: tuple[tuple[str, api.WorktreeOperation], ...] = (
    ("rebase-merge", "rebase"),
    ("rebase-apply", "rebase"),
    ("MERGE_HEAD", "merge"),
    ("CHERRY_PICK_HEAD", "cherry_pick"),
    ("REVERT_HEAD", "revert"),
    ("BISECT_LOG", "bisect"),
)


@dataclass(frozen=True)
class WorktreeRequest:
    """A tracked branch in the repo at ``repo_path``."""

    repo_id: int
    repo_path: Path
    branch: str


def parse_status(output: str) -> dict[str, int | None]:
    """The counts in ``git status --porcelain=v2 --branch`` output."""
    counts: dict[str, int | None] = {
        "conflicted": 0,
        "staged": 0,
        "modified": 0,
        "deleted": 0,
        "renamed": 0,
        "untracked": 0,
        "ahead": None,
        "behind": None,
    }

    def add(name: str) -> None:
        counts[name] = (counts[name] or 0) + 1

    for line in output.splitlines():
        if line.startswith("# branch.ab "):
            ahead, behind = line.split()[2:4]
            counts["ahead"], counts["behind"] = int(ahead[1:]), int(behind[1:])
        elif line.startswith("u "):
            add("conflicted")
        elif line.startswith(("1 ", "2 ")):
            index, tree = line[2], line[3]
            if index != ".":
                add("staged")
            if tree in "MT":
                add("modified")
            if "D" in (index, tree):
                add("deleted")
            if line.startswith("2 ") and "R" in (index, tree):
                add("renamed")
        elif line.startswith("? "):
            add("untracked")
    return counts


def _operation(git: GitRunner, worktree: Path) -> api.WorktreeOperation | None:
    """The operation in progress in ``worktree``, from the markers git leaves."""
    args: list[str] = []
    for marker, _ in _MARKERS:
        args += ["--git-path", marker]
    found = git(worktree, ["rev-parse", *args])
    if found is None:
        return None
    for (_, operation), path in zip(_MARKERS, found.splitlines(), strict=True):
        located = Path(path) if Path(path).is_absolute() else worktree / path
        if not located.exists():
            continue
        if located.name == "rebase-apply" and (located / "applying").exists():
            return "am"
        return operation
    return None


def read_worktree(git: GitRunner, worktree: Path) -> api.WorktreeGitState | None:
    status = git(worktree, ["status", "--porcelain=v2", "--branch"])
    if status is None:
        return None
    return api.WorktreeGitState(
        operation=_operation(git, worktree),
        **parse_status(status),  # type: ignore[arg-type]
    )


class WorktreeStateFeed:
    """The state of each tracked branch's worktree (``None`` until read).
    ``requests()`` lists the branches; ``git`` is how git is run (injected so
    tests need no repository); ``changed()`` is called when a state moves."""

    def __init__(
        self,
        *,
        requests: Callable[[], Sequence[WorktreeRequest]],
        changed: Callable[[], None],
        git: GitRunner = run_git,
        worktrees: Callable[[Path], dict[str, Path]] = lambda root: worktree_paths(
            root=root
        ),
        interval: float = DEFAULT_INTERVAL_SECONDS,
        sleep: Callable[[float], object] = asyncio.sleep,
    ) -> None:
        self._requests = requests
        self._changed = changed
        self._git = git
        self._worktrees = worktrees
        self._interval = interval
        self._sleep = sleep
        self._states: dict[BranchKey, api.WorktreeGitState] = {}

    def state(self, repo_id: int, branch: str) -> api.WorktreeGitState | None:
        return self._states.get((repo_id, branch))

    def refresh(self) -> None:
        """Reads every branch that has a worktree. Runs git, so not on the
        event loop."""
        paths: dict[Path, dict[str, Path]] = {}
        states: dict[BranchKey, api.WorktreeGitState] = {}
        for request in self._requests():
            if request.repo_path not in paths:
                try:
                    paths[request.repo_path] = self._worktrees(request.repo_path)
                except OSError, subprocess.CalledProcessError:
                    # A repo that is gone or not readable has no worktrees to show.
                    paths[request.repo_path] = {}
            worktree = paths[request.repo_path].get(request.branch)
            if worktree is None:
                continue
            read = read_worktree(self._git, worktree)
            if read is not None:
                states[(request.repo_id, request.branch)] = read
        moved = states != self._states
        self._states = states
        if moved:
            self._changed()

    async def run(self, hub: EventHub) -> None:
        """Reads while a page is open."""
        while True:
            await hub.wait_for_subscriber()
            while hub.watched():
                try:
                    await asyncio.to_thread(self.refresh)
                except Exception:  # noqa: BLE001
                    # A background pass: tried again at the next tick.
                    _log.exception("could not read the worktrees' git state")
                await self._sleep(self._interval)  # type: ignore[misc]
