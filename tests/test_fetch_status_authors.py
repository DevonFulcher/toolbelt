"""``fetch_status`` hands the comment labeller to the PR lookup only while the
``classify_comments`` setting is not ``false``."""

import asyncio
from pathlib import Path

import pytest

from toolbelt.git.stack.store import StackStore, default_db_path
from toolbelt.ui import app as app_module
from toolbelt.ui.app import _classify_comments_on, fetch_status
from toolbelt.ui.comment_authors import CLASSIFY_COMMENTS_SETTING
from toolbelt.ui.pr_fetch import NO_SNAPSHOT


def set_classify(value: str | None) -> None:
    store = StackStore(default_db_path())
    if value is not None:
        store.set_setting(CLASSIFY_COMMENTS_SETTING, value)
    store.close()


@pytest.fixture
def passed(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    seen: list[object] = []

    async def fake_fetch_snapshot(branch, root, *, graphql, authors=None, **_):
        seen.append(authors)
        return NO_SNAPSHOT

    monkeypatch.setattr(app_module, "fetch_snapshot", fake_fetch_snapshot)
    monkeypatch.setattr(app_module, "conflict_for", lambda *a, **k: None)
    return seen


def run(authors: object, classifying) -> None:
    asyncio.run(
        fetch_status(
            "devon/a",
            Path("/repo"),
            graphql=None,  # type: ignore[arg-type]
            authors=authors,  # type: ignore[arg-type]
            classifying=classifying,
        )
    )


def test_authors_are_passed_while_classifying_is_on(passed: list[object]) -> None:
    authors = object()

    run(authors, lambda: True)

    assert passed == [authors]


def test_no_authors_are_passed_while_classifying_is_off(passed: list[object]) -> None:
    run(object(), lambda: False)

    assert passed == [None]


def test_the_setting_defaults_on_and_false_turns_it_off() -> None:
    assert _classify_comments_on() is True
    set_classify("false")
    assert _classify_comments_on() is False
    set_classify("true")
    assert _classify_comments_on() is True
