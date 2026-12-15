"""How far each branch is behind the base branch, and bringing it up to date
from the card (see ``docs/behind-base.md``).

``BehindBaseFeed`` counts, for each tracked branch, the commits of
``origin/<base>`` it does not contain (``git rev-list --count
<branch>..origin/<base>``, ``<base>`` being the trunk its stack hangs off).
While a page is open it fetches the base from origin and recounts every
``interval`` seconds, so the count does not depend on the local ``main``.

``SyncBaseTracker`` runs `toolbelt git sync --merge-base-branch` in the
branch's worktree, exactly as typing it there would: it merges ``origin/<base>``
into the top of the branch's stack, flows the change down the stack and pushes.
It keeps what the card shows while it runs and why it failed, until the next
attempt.
"""

import asyncio
import logging
import os
import shutil
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from toolbelt import logged_process
from toolbelt.git.stack.store import Parents
from toolbelt.ui import api_models as api
from toolbelt.ui.live_status import EventHub
from toolbelt.ui.set_parent import OUTPUT_LIMIT, failure_reason

_log = logging.getLogger(__name__)

type BranchKey = tuple[int, str]

#: Seconds between fetching the base and recounting, while a page is open.
DEFAULT_INTERVAL_SECONDS = 300.0

#: How long a fetched base is trusted before the Review view fetches it again.
REVIEW_FETCH_MAX_AGE_SECONDS = 60.0

#: Runs ``git <args>`` in the directory and returns its output, or ``None``
#: when git failed (or the directory is not there).
type GitRunner = Callable[[Path, Sequence[str]], str | None]


def stack_trunk(parents: Parents, name: str) -> str | None:
    """The trunk the stack of ``name`` hangs off (its topmost parent, which is
    not a tracked branch); ``None`` when the branch has no recorded parent."""
    parent = parents.get(name)
    if parent is None:
        return None
    trunk = parent
    for _ in range(len(parents)):
        if trunk not in parents:
            break
        trunk = parents[trunk]
    return trunk


def run_git(directory: Path, args: Sequence[str]) -> str | None:
    try:
        result = logged_process.run(
            ["git", *args],
            cwd=directory,
            capture_output=True,
            text=True,
            check=False,
            # A fetch that wants a password must fail, not wait for one.
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
        )
    except OSError:
        return None
    return result.stdout if result.returncode == 0 else None


@dataclass(frozen=True)
class BehindRequest:
    """A branch to count: in the repo at ``repo_path``, against ``origin/<base>``."""

    repo_id: int
    repo_path: Path
    branch: str
    base: str


class BehindBaseFeed:
    """The commits each tracked branch is behind its base (``None`` until the
    first count). ``requests()`` lists the branches; ``git`` is how git is run
    (injected so tests need no repository); ``changed()`` is called when a count
    moves."""

    def __init__(
        self,
        *,
        requests: Callable[[], list[BehindRequest]],
        git: GitRunner = run_git,
        changed: Callable[[], None],
        interval: float = DEFAULT_INTERVAL_SECONDS,
        sleep: Callable[[float], object] = asyncio.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._requests = requests
        self._git = git
        self._changed = changed
        self._interval = interval
        self._sleep = sleep
        self._clock = clock
        self._counts: dict[BranchKey, tuple[str, int]] = {}
        self._fetched_at: dict[tuple[Path, str], float] = {}
        self._fetch_lock = threading.Lock()

    def state(self, repo_id: int, branch: str) -> tuple[str, int] | None:
        """``(base, commits behind)`` of the branch, once counted."""
        return self._counts.get((repo_id, branch))

    def fetch_base(self, repo_path: Path, base: str, *, max_age: float = 0.0) -> None:
        """Fetches ``origin/<base>`` unless it was fetched (or tried) less than
        ``max_age`` seconds ago; the Review view calls it before it diffs
        against the base. A failed fetch leaves the last fetched
        ``origin/<base>`` as it was. Runs git, so not on the event loop."""
        key = (repo_path, base)
        with self._fetch_lock:
            last = self._fetched_at.get(key)
            if last is not None and self._clock() - last < max_age:
                return
            self._fetched_at[key] = self._clock()
        if (
            self._git(repo_path, ("fetch", "--quiet", "--no-tags", "origin", base))
            is None
        ):
            _log.warning("could not fetch origin/%s in %s", base, repo_path)

    def refresh(self, repo_id: int | None = None) -> None:
        """Fetches each base and recounts, for one repo or all. Runs git, so
        not on the event loop."""
        requests = [
            request
            for request in self._requests()
            if repo_id is None or request.repo_id == repo_id
        ]
        fetched: set[tuple[int, str]] = set()
        counts = {
            key: found
            for key, found in self._counts.items()
            if repo_id is not None and key[0] != repo_id
        }
        for request in requests:
            if (request.repo_id, request.base) not in fetched:
                fetched.add((request.repo_id, request.base))
                self.fetch_base(request.repo_path, request.base)
            counted = self._git(
                request.repo_path,
                ("rev-list", "--count", f"{request.branch}..origin/{request.base}"),
            )
            if counted is not None and counted.strip().isdigit():
                counts[(request.repo_id, request.branch)] = (
                    request.base,
                    int(counted),
                )
        moved = counts != self._counts
        self._counts = counts
        if moved:
            self._changed()

    async def run(self, hub: EventHub) -> None:
        """Counts while a page is open."""
        while True:
            await hub.wait_for_subscriber()
            while hub.watched():
                try:
                    await asyncio.to_thread(self.refresh)
                except Exception:  # noqa: BLE001
                    # A background pass: tried again at the next tick.
                    _log.exception("could not count the commits behind the base")
                await self._sleep(self._interval)  # type: ignore[misc]


@dataclass(frozen=True)
class SyncBaseOutcome:
    ok: bool
    output: str


def run_toolbelt_sync_base(worktree: Path) -> SyncBaseOutcome:
    """Run `toolbelt git sync --merge-base-branch` in ``worktree``, the checkout
    of the branch whose stack is brought up to date."""
    executable = shutil.which("toolbelt") or sys.argv[0]
    try:
        result = logged_process.run(
            [executable, "git", "sync", "--merge-base-branch"],
            cwd=worktree,
            capture_output=True,
            text=True,
            check=False,
        )
    except Exception as error:  # noqa: BLE001 - reported to the page
        return SyncBaseOutcome(ok=False, output=f"{type(error).__name__}: {error}")
    output = (result.stdout + result.stderr).strip()
    return SyncBaseOutcome(ok=result.returncode == 0, output=output[-OUTPUT_LIMIT:])


class SyncBaseTracker:
    """The syncs in flight and the reasons the last ones failed.

    ``runner(worktree)`` does the work (off the event loop); ``settled(repo_id)``
    is called (off the event loop) when it ends, so the counts are read again
    before ``changed()`` tells the card; ``changed()`` is also called when a
    sync starts."""

    def __init__(
        self,
        *,
        runner: Callable[[Path], SyncBaseOutcome],
        settled: Callable[[int], None],
        changed: Callable[[], None],
    ) -> None:
        self._runner = runner
        self._settled = settled
        self._changed = changed
        self._syncing: set[BranchKey] = set()
        self._notice: dict[BranchKey, str] = {}
        self._tasks: set[asyncio.Task[None]] = set()

    def state(self, repo_id: int, branch: str) -> tuple[bool, str | None]:
        """``(a sync is running, why the last one failed)`` of the branch."""
        key = (repo_id, branch)
        return key in self._syncing, self._notice.get(key)

    def start(self, repo_id: int, branch: str, *, worktree: Path) -> bool:
        """Starts the sync in the background; false when one of the branch is
        already running. Needs a running event loop."""
        key = (repo_id, branch)
        if key in self._syncing:
            return False
        self._notice.pop(key, None)
        # Marked now, not once the task gets its turn, so nothing else starts it.
        self._syncing.add(key)
        task = asyncio.create_task(self._sync(key, worktree))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        self._changed()
        return True

    async def _sync(self, key: BranchKey, worktree: Path) -> None:
        try:
            outcome = await asyncio.to_thread(self._runner, worktree)
        except Exception as error:  # noqa: BLE001 - reported to the card
            outcome = SyncBaseOutcome(
                ok=False, output=f"{type(error).__name__}: {error}"
            )
        self._syncing.discard(key)
        if not outcome.ok:
            reason = failure_reason(outcome.output)
            self._notice[key] = reason or "Syncing with the base branch failed."
        try:
            await asyncio.to_thread(self._settled, key[0])
        finally:
            self._changed()


def behind_base_info(
    feed: BehindBaseFeed, syncs: SyncBaseTracker
) -> Callable[[int, str], api.BehindBaseInfo | None]:
    """The card's view of a branch: its count and the state of its sync."""

    def info(repo_id: int, branch: str) -> api.BehindBaseInfo | None:
        counted = feed.state(repo_id, branch)
        if counted is None:
            return None
        syncing, notice = syncs.state(repo_id, branch)
        return api.BehindBaseInfo(
            base=counted[0], behind=counted[1], syncing=syncing, notice=notice
        )

    return info
