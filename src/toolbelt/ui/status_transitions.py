"""Records when a branch's observed lanes change (``status_transitions``
table): the value each ``ObservedLane`` reads from a lookup (``timeline_lanes``:
merge conflicts, open review threads and the CI rollup), as the status
refresher sees it.

GitHub has no event for a PR becoming conflicting or for review threads
opening or resolving, so those lanes can only draw what ``tt ui`` itself saw
(the CI lane is drawn from GitHub's per-commit history wherever it is known and
from this record only elsewhere). A value is recorded when it differs from the
last one recorded for the branch; the first lookup of a branch records its
baseline at that moment.
"""

from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from toolbelt.git.stack.status import BranchStatus
from toolbelt.git.stack.store import StackStore, default_db_path
from toolbelt.ui.timeline_lanes import observed_values


class StatusTransitionRecorder:
    """Called from worker threads (it opens its own store, like the lookup
    cache)."""

    def __init__(self, db_path: Callable[[], Path] = default_db_path) -> None:
        self._db_path = db_path

    def observe(
        self, repo_id: int, branch: str, status: BranchStatus, at: datetime
    ) -> bool:
        """Record what changed; returns whether anything did."""
        store = StackStore(self._db_path())
        try:
            changed = False
            for dimension, value in observed_values(status).items():
                changed |= store.record_status_transition(
                    repo_id, branch, dimension, value, at
                )
            return changed
        finally:
            store.close()
