"""Opens a branch's changes in crit (https://crit.md) from the page, as typing
`crit --range <parent>..<branch>` in the branch's checkout would: crit serves
the review in the browser and keeps running until the review is finished, so it
is started detached and the page only learns that it started.

The parent is compared as GitHub has it (``origin/<parent>``, fetched first):
a local branch of the same name is often behind, and then the range would show
what the parent has since gained as this branch's changes.
"""

import shutil
import subprocess
from pathlib import Path

from toolbelt import logged_process

#: Longest wait for the fetch of the parent.
FETCH_TIMEOUT_SECONDS = 30

#: The crit processes this page started that may still be running, by checkout
#: and range: a second click for one of them must not start another.
_started: dict[tuple[Path, str], logged_process.Popen] = {}


class CritUnavailable(Exception):
    """crit cannot be opened (it is not installed, or is open already)."""


def _git(directory: Path, *args: str, timeout: float | None = None) -> int:
    """Run git in ``directory`` and return its exit code; a command past
    ``timeout`` seconds is killed (``subprocess.TimeoutExpired``)."""
    process = logged_process.Popen(
        ["git", *args],
        cwd=directory,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        return process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
        raise


def comparison_base(directory: Path, base: str) -> str:
    """The ref to compare a branch with ``base`` (its parent) against:
    ``origin/<base>`` after fetching it, else ``base`` itself (no remote, no such
    branch there, or the fetch failed)."""
    try:
        _git(
            directory,
            "fetch",
            "--quiet",
            "origin",
            base,
            timeout=FETCH_TIMEOUT_SECONDS,
        )
        found = _git(
            directory, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{base}"
        )
    except OSError, subprocess.TimeoutExpired:
        return base
    return f"origin/{base}" if found == 0 else base


def open_in_crit(directory: Path, base: str, head: str) -> None:
    """Start `crit --range <base>..<head>` in ``directory`` (a checkout of the
    branch's repo) and return at once."""
    executable = shutil.which("crit")
    if executable is None:
        raise CritUnavailable("crit is not installed: `brew install crit`.")
    base_ref = comparison_base(directory, base)
    key = (directory, f"{base_ref}..{head}")
    running = _started.get(key)
    if running is not None and running.poll() is None:
        raise CritUnavailable(
            f"crit is already open for {head} against {base_ref}: switch to its "
            "tab (finish or close that review to open a new one)."
        )
    try:
        _started[key] = logged_process.Popen(
            [executable, "--range", f"{base_ref}..{head}"],
            cwd=directory,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as error:
        raise CritUnavailable(f"crit could not be started: {error}") from error
