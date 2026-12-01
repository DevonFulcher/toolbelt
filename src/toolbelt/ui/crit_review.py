"""Opens a branch's changes in crit (https://crit.md) from the page, as typing
`crit --range <parent>..<branch>` in the branch's checkout would: crit serves
the review in the browser and keeps running until the review is finished, so it
is started detached and the page only learns that it started."""

import shutil
import subprocess
from pathlib import Path

from toolbelt import logged_process


class CritUnavailable(Exception):
    """crit is not installed (or could not be started)."""


def open_in_crit(directory: Path, base: str, head: str) -> None:
    """Start `crit --range <base>..<head>` in ``directory`` (a checkout of the
    branch's repo) and return at once."""
    executable = shutil.which("crit")
    if executable is None:
        raise CritUnavailable("crit is not installed: `brew install crit`.")
    try:
        logged_process.Popen(
            [executable, "--range", f"{base}..{head}"],
            cwd=directory,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as error:
        raise CritUnavailable(f"crit could not be started: {error}") from error
