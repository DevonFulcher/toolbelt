"""The hours the merge queue does not start merges on its own."""

from datetime import UTC, datetime, time

import pytest

from toolbelt.ui.merge_queue_pause import (
    DEFAULT_PAUSE_HOURS,
    PauseHours,
    merge_queue_pause_hours,
    pause_hours_for,
    paused_until,
)


def at(day: int, hour: int, minute: int = 0) -> datetime:
    # November 2026: the 2nd and 9th are Mondays, the 6th a Friday, the 7th a Saturday.
    return datetime(2026, 11, day, hour, minute, tzinfo=UTC)


@pytest.mark.parametrize(
    ("now", "resumes"),
    [
        (at(2, 16), at(3, 8)),  # Monday 16:00: paused until Tuesday 08:00
        (at(2, 23, 30), at(3, 8)),
        (at(3, 0), at(3, 8)),  # after midnight: the same morning
        (at(3, 7, 59), at(3, 8)),
        (at(5, 16), at(6, 8)),  # Thursday evening: Friday morning
        (at(6, 15), at(9, 8)),  # Friday 15:00, an hour earlier: until Monday
        (at(6, 20), at(9, 8)),
        (at(7, 1), at(9, 8)),  # Saturday, all day
        (at(7, 12), at(9, 8)),
        (at(8, 9), at(9, 8)),  # Sunday, all day
        (at(8, 23), at(9, 8)),
        (at(9, 7, 59), at(9, 8)),  # Monday morning, before it resumes
    ],
)
def test_it_is_paused_from_the_evening_until_eight(now, resumes):
    assert paused_until(now) == resumes


@pytest.mark.parametrize(
    "now",
    [
        at(2, 8),
        at(2, 12),
        at(2, 15, 59),
        at(6, 8),
        at(6, 14, 59),
        at(9, 8),
        at(9, 15, 59),
    ],
)
def test_it_is_not_paused_in_the_day(now):
    assert paused_until(now) is None


LATE_HOURS = PauseHours(
    pause_from=time(17, 0), pause_from_on_friday=time(16, 0), resume_at=time(9, 0)
)


@pytest.mark.parametrize(
    ("now", "resumes"),
    [
        (at(2, 16, 30), None),  # not yet paused at 16:30
        (at(2, 17), at(3, 9)),
        (at(3, 8, 30), at(3, 9)),  # still paused before 09:00
        (at(3, 9), None),
        (at(6, 15, 30), None),  # Friday: from 16:00
        (at(6, 16), at(9, 9)),
        (at(7, 12), at(9, 9)),  # the weekend still pauses
    ],
)
def test_a_repo_can_set_its_own_hours(now, resumes):
    assert paused_until(now, LATE_HOURS) == resumes


@pytest.mark.parametrize(
    "now", [at(2, 16), at(2, 23), at(3, 3), at(6, 20), at(7, 12), at(8, 23)]
)
def test_an_unbounded_repo_is_never_paused(now):
    assert paused_until(now, None) is None


def test_the_hours_of_the_config_file(tmp_path):
    config = tmp_path / "config.yaml"
    config.write_text(
        "merge_queue_pause:\n"
        "  dbt-labs/ai-workflows: unbounded\n"
        "  dbt-labs/late:\n"
        "    from: '17:00'\n"
        "    resume: '09:00'\n"
        "  dbt-labs/friday:\n"
        "    friday_from: '12:00'\n"
    )

    assert merge_queue_pause_hours(config) == {
        "dbt-labs/ai-workflows": None,
        "dbt-labs/late": LATE_HOURS,  # Friday: an hour before from
        "dbt-labs/friday": PauseHours(pause_from_on_friday=time(12, 0)),
    }


def test_no_config_file_or_section_lists_no_repo(tmp_path):
    assert merge_queue_pause_hours(tmp_path / "missing.yaml") == {}
    other = tmp_path / "config.yaml"
    other.write_text("tasks: {}\n")
    assert merge_queue_pause_hours(other) == {}


@pytest.mark.parametrize("value", ["sometimes", "{from: '07:00'}", "{until: '17:00'}"])
def test_a_malformed_setting_is_refused(tmp_path, value):
    config = tmp_path / "config.yaml"
    config.write_text(f"merge_queue_pause:\n  dbt-labs/x: {value}\n")

    with pytest.raises((TypeError, ValueError)):
        merge_queue_pause_hours(config)


def test_a_repo_that_is_not_listed_keeps_the_default_hours():
    settings = {"dbt-labs/ai-workflows": None}

    assert pause_hours_for(settings, "dbt-labs/ai-platform") == DEFAULT_PAUSE_HOURS
    assert pause_hours_for(settings, None) == DEFAULT_PAUSE_HOURS
    assert pause_hours_for({}, "dbt-labs/ai-workflows") == DEFAULT_PAUSE_HOURS


@pytest.mark.parametrize("slug", ["dbt-labs/ai-workflows", "DBT-Labs/AI-Workflows"])
def test_ai_workflows_is_unbounded_in_the_config_file(tmp_path, slug):
    config = tmp_path / "config.yaml"
    config.write_text("merge_queue_pause:\n  dbt-labs/ai-workflows: unbounded\n")

    settings = merge_queue_pause_hours(config)

    assert pause_hours_for(settings, slug) is None
    assert paused_until(at(2, 20), pause_hours_for(settings, slug)) is None
    assert paused_until(at(2, 20), pause_hours_for(settings, "dbt-labs/ai-platform"))


def test_a_repo_is_found_by_its_name_alone():
    assert pause_hours_for({"ai-workflows": None}, "dbt-labs/ai-workflows") is None
