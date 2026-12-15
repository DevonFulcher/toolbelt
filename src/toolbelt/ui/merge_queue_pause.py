"""When the merge queue does not start merges on its own: by default from 16:00
(15:00 on Fridays) until 08:00 the next morning, and all day on Saturday and
Sunday (until Monday 08:00), local time. A queued PR stays queued through it and
merges once the window ends and it is ready; the Merge button is not affected.

``merge_queue_pause`` in toolbelt's config file sets the hours per repo, keyed by
``owner/name`` or just the name, any case (see ``toolbelt.git.repo_pull.
default_config_path``); a repo that is not listed keeps the default hours::

    merge_queue_pause:
      dbt-labs/ai-workflows: unbounded    # never paused
      dbt-labs/other:                     # every key is optional
        from: "17:00"                     # pause from (default 16:00)
        friday_from: "16:00"              # on Fridays (default: an hour before from)
        resume: "09:00"                   # resume at (default 08:00)
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from pathlib import Path

lazy import yaml

_FRIDAY = 4
_SATURDAY = 5

UNBOUNDED = "unbounded"


@dataclass(frozen=True)
class PauseHours:
    """The daily pause of one repo's queue: from ``pause_from`` (``pause_from_on_friday``
    on Fridays) until ``resume_at`` the next morning, and all weekend. A repo
    that is never paused has no ``PauseHours`` (``None``)."""

    pause_from: time = time(16, 0)
    pause_from_on_friday: time = time(15, 0)
    resume_at: time = time(8, 0)

    def __post_init__(self) -> None:
        if not self.resume_at < min(self.pause_from, self.pause_from_on_friday):
            raise ValueError(
                f"the queue must resume ({self.resume_at}) before it pauses "
                f"({self.pause_from}, {self.pause_from_on_friday} on Fridays)"
            )


DEFAULT_PAUSE_HOURS = PauseHours()


def paused_until(
    local_now: datetime, hours: PauseHours | None = DEFAULT_PAUSE_HOURS
) -> datetime | None:
    """The time the queue resumes, or ``None`` when it is not paused. ``hours`` is
    the repo's pause (``None``: the repo's queue is never paused).
    ``local_now`` is the current time in the zone whose clock the hours mean."""
    if hours is None:
        return None
    weekday = local_now.weekday()
    resume_today = datetime.combine(local_now.date(), hours.resume_at, local_now.tzinfo)
    if weekday >= _SATURDAY:
        return resume_today + timedelta(days=7 - weekday)  # the next Monday
    if local_now.time() < hours.resume_at:
        return resume_today
    start = hours.pause_from_on_friday if weekday == _FRIDAY else hours.pause_from
    if local_now.time() >= start:
        days = 3 if weekday == _FRIDAY else 1
        return resume_today + timedelta(days=days)
    return None


def _time(value: object) -> time:
    return time.fromisoformat(str(value))


def _hours_from_config(value: object) -> PauseHours | None:
    if value == UNBOUNDED:
        return None
    if not isinstance(value, dict):
        raise TypeError(f"merge_queue_pause: expected '{UNBOUNDED}' or a mapping")
    unknown = set(value) - {"from", "friday_from", "resume"}
    if unknown:
        raise ValueError(f"merge_queue_pause: unknown keys {sorted(unknown)}")
    default = DEFAULT_PAUSE_HOURS
    pause_from = _time(value["from"]) if "from" in value else default.pause_from
    friday = (datetime.combine(datetime.min, pause_from) - timedelta(hours=1)).time()
    return PauseHours(
        pause_from=pause_from,
        pause_from_on_friday=_time(value["friday_from"])
        if "friday_from" in value
        else friday,
        resume_at=_time(value["resume"]) if "resume" in value else default.resume_at,
    )


def merge_queue_pause_hours(config_file: Path) -> dict[str, PauseHours | None]:
    """The ``merge_queue_pause`` section: the hours (``None``: never paused) of
    each listed repo, by the name written in the config (empty when the key or
    the file is missing)."""
    if not config_file.exists():
        return {}
    listed = (yaml.safe_load(config_file.read_text()) or {}).get("merge_queue_pause")
    return {
        str(repo): _hours_from_config(value) for repo, value in (listed or {}).items()
    }


def pause_hours_for(
    settings: Mapping[str, PauseHours | None], slug: str | None
) -> PauseHours | None:
    """The pause of the repo ``slug`` (``owner/name``): the listed hours
    (``owner/name`` or just the name, case-insensitive, as
    ``allows_merge_without_review`` matches), else the default. ``None`` means the
    repo's queue is never paused."""
    if slug is not None:
        for repo, hours in settings.items():
            if repo.lower() in (slug.lower(), slug.lower().split("/")[-1]):
                return hours
    return DEFAULT_PAUSE_HOURS
