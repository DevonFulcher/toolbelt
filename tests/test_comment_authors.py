"""Telling a person's review comments from an AI's with a model: the labels
kept per comment, the bias toward ``human``, and the background judging."""

import asyncio
import json
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from test_pr_fetch import ROOT, Graphql, no_sleep, pr_node, response

from toolbelt.autonomous_agents.limits import AgentLimits
from toolbelt.git.stack.status import CommentKey
from toolbelt.ui.comment_authors import (
    Answer,
    CommentAuthors,
    CommentLabels,
    CommentModel,
    CommentToJudge,
    Judgement,
    SdkCommentModel,
    comments_to_judge,
    parse_answers,
)
from toolbelt.ui.pr_fetch import fetch_snapshot

AI_BODY = "**Severity: medium**\n\n## Summary\nThis walkthrough covers the change."
HUMAN_BODY = "why not reuse the helper in utils?"


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 14, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class FakeModel(CommentModel):
    """Answers by what the body says; records the batches it was asked."""

    name = "fake-model"

    def __init__(
        self, answers: dict[str, Answer] | None = None, *, cost_usd: float = 0.01
    ) -> None:
        self.answers = answers or {}
        self.cost_usd = cost_usd
        self.batches: list[list[str]] = []
        self.failure: Exception | None = None

    async def judge(self, comments: Sequence[CommentToJudge]) -> Judgement:
        self.batches.append([comment.body for comment in comments])
        if self.failure is not None:
            raise self.failure
        return Judgement(
            {
                comment.key: self.answers.get(comment.body, Answer("human", "high"))
                for comment in comments
            },
            self.cost_usd,
        )


def comment(
    comment_id: str, body: str, *, login: str = "sam", typename: str = "User"
) -> CommentToJudge:
    return CommentToJudge(
        key=CommentKey.of({"id": comment_id, "body": body}),  # type: ignore[arg-type]
        login=login,
        account_type=typename,
        author_association="MEMBER",
        body=body,
    )


class Fixture:
    def __init__(self, tmp_path: Path, model: FakeModel, **options) -> None:
        self.clock = Clock()
        self.model = model
        self.labelled: list[object] = []
        self.labels = CommentLabels(tmp_path / "comment_authors.db")
        self.authors = CommentAuthors(
            self.labels,
            model,
            AgentLimits(),
            self.clock,
            on_labeled=self.labelled.append,
            **options,
        )

    def ai(self, *comments: CommentToJudge, owner: object = "a") -> set[str]:
        async def run() -> frozenset[CommentKey]:
            found = await self.authors.ai_comments(comments, owner=owner)
            await self.authors.settled()
            return found

        asyncio.run(run())
        # What a later lookup sees, once the labels were kept.
        return {
            key.comment_id
            for key in asyncio.run(self.authors.ai_comments(comments, owner=owner))
        }


def ai_model() -> FakeModel:
    return FakeModel({AI_BODY: Answer("ai", "high")})


def test_a_clearly_ai_comment_is_labelled_ai_once_judged(tmp_path: Path) -> None:
    fixture = Fixture(tmp_path, ai_model())

    assert fixture.ai(comment("c1", AI_BODY)) == {"c1"}
    assert fixture.labelled == ["a"]


def test_a_clearly_human_comment_stays_human_and_nothing_is_reported(
    tmp_path: Path,
) -> None:
    fixture = Fixture(tmp_path, ai_model())

    assert fixture.ai(comment("c1", HUMAN_BODY)) == set()
    assert fixture.labelled == []


def test_an_ambiguous_comment_is_human(tmp_path: Path) -> None:
    model = FakeModel(
        {
            "medium": Answer("ai", "medium"),
            "low": Answer("ai", "low"),
            "unsure": Answer("unsure", "high"),
        }
    )
    fixture = Fixture(tmp_path, model)

    found = fixture.ai(
        comment("c1", "medium"), comment("c2", "low"), comment("c3", "unsure")
    )

    assert found == set()
    assert len(model.batches) == 1


def test_a_comment_is_unlabelled_so_human_until_the_model_answers(
    tmp_path: Path,
) -> None:
    fixture = Fixture(tmp_path, ai_model())

    async def first_look() -> frozenset[CommentKey]:
        found = await fixture.authors.ai_comments([comment("c1", AI_BODY)], owner="a")
        # The judgement is started, not waited for.
        assert fixture.model.batches == []
        await fixture.authors.settled()
        return found

    assert asyncio.run(first_look()) == frozenset()


def test_a_failed_judgement_is_human_and_asked_again_after_the_retry_gap(
    tmp_path: Path,
) -> None:
    model = ai_model()
    model.failure = TimeoutError("too slow")
    fixture = Fixture(tmp_path, model, retry_seconds=600)

    assert fixture.ai(comment("c1", AI_BODY)) == set()
    assert fixture.ai(comment("c1", AI_BODY)) == set()
    assert len(model.batches) == 1  # not asked again at once

    model.failure = None
    fixture.clock.now += timedelta(seconds=601)

    assert fixture.ai(comment("c1", AI_BODY)) == {"c1"}
    assert len(model.batches) == 2


def test_output_that_cannot_be_parsed_is_human() -> None:
    key = CommentKey("c1", "h")

    assert parse_answers("I think it is AI", {"1": key}) == {}
    assert parse_answers("[not json", {"1": key}) == {}
    assert parse_answers('{"ref": "1"}', {"1": key}) == {}
    assert (
        parse_answers('[{"ref": "9", "label": "ai", "confidence": "high"}]', {"1": key})
        == {}
    )
    assert parse_answers('[{"ref": "1", "label": "ai"}]', {"1": key}) == {}


def test_a_label_is_kept_so_a_comment_is_judged_once(tmp_path: Path) -> None:
    model = ai_model()
    fixture = Fixture(tmp_path, model)

    fixture.ai(comment("c1", AI_BODY))
    fixture.ai(comment("c1", AI_BODY))

    assert len(model.batches) == 1
    # A new process reads the same labels.
    again = Fixture(tmp_path, model)
    assert again.ai(comment("c1", AI_BODY)) == {"c1"}
    assert len(model.batches) == 1


def test_an_edited_comment_is_judged_again(tmp_path: Path) -> None:
    model = FakeModel({AI_BODY: Answer("ai", "high")})
    fixture = Fixture(tmp_path, model)
    fixture.ai(comment("c1", AI_BODY))

    assert fixture.ai(comment("c1", HUMAN_BODY)) == set()
    assert model.batches == [[AI_BODY], [HUMAN_BODY]]


def test_all_the_unlabelled_comments_of_a_pr_go_in_one_request(tmp_path: Path) -> None:
    model = ai_model()
    fixture = Fixture(tmp_path, model)
    fixture.ai(comment("c1", HUMAN_BODY))
    model.batches.clear()

    found = fixture.ai(
        comment("c1", HUMAN_BODY),
        comment("c2", AI_BODY),
        comment("c3", "another"),
        comment("c4", "and another"),
    )

    assert found == {"c2"}
    assert model.batches == [[AI_BODY, "another", "and another"]]


def test_the_daily_budget_stops_the_requests(tmp_path: Path) -> None:
    model = FakeModel(cost_usd=0.30)
    fixture = Fixture(tmp_path, model)
    fixture.ai(comment("c1", HUMAN_BODY))  # costs more than the $0.25 a day

    fixture.ai(comment("c2", AI_BODY))

    assert model.batches == [[HUMAN_BODY]]

    fixture.clock.now += timedelta(days=1, minutes=1)
    fixture.ai(comment("c2", AI_BODY))

    assert model.batches == [[HUMAN_BODY], [AI_BODY]]


def test_turned_off_nothing_is_asked(tmp_path: Path) -> None:
    model = ai_model()
    fixture = Fixture(tmp_path, model, enabled=lambda: False)

    assert fixture.ai(comment("c1", AI_BODY)) == set()
    assert model.batches == []


def node_with_threads(*threads: dict) -> dict:
    return pr_node(reviewThreads={"nodes": list(threads)})


def thread(
    comment_id: str,
    body: str,
    *,
    login: str = "sam",
    typename: str = "User",
    resolved: bool = False,
) -> dict:
    return {
        "isResolved": resolved,
        "comments": {
            "nodes": [
                {
                    "id": comment_id,
                    "authorAssociation": "MEMBER",
                    "author": {"__typename": typename, "login": login},
                    "body": body,
                    "url": f"https://github.com/o/r/pull/42#{comment_id}",
                }
            ]
        },
    }


def test_only_comments_nothing_else_settles_are_sent_to_the_model() -> None:
    node = node_with_threads(
        thread("c1", HUMAN_BODY),
        thread("c2", HUMAN_BODY, resolved=True),
        thread(
            "c3", HUMAN_BODY, login="copilot-pull-request-reviewer[bot]", typename="Bot"
        ),
        thread("c4", HUMAN_BODY, login="copilot"),
        thread("c5", "**Codex (AI) review:** looks fine"),
        thread("c6", "   "),
        {"isResolved": False, "comments": {"nodes": []}},
    )

    assert [c.key.comment_id for c in comments_to_judge(node)] == ["c1"]


def test_the_ai_labels_move_threads_to_the_bots_side_of_the_counts(
    tmp_path: Path,
) -> None:
    node = node_with_threads(
        thread("c1", AI_BODY, login="devon-teammate"),
        thread("c2", HUMAN_BODY),
        thread(
            "c3", "plain", login="copilot-pull-request-reviewer[bot]", typename="Bot"
        ),
    )
    fixture = Fixture(tmp_path, ai_model())

    async def look():
        graphql = Graphql(response(node))
        snapshot = await fetch_snapshot(
            "devon/a", ROOT, graphql=graphql, sleep=no_sleep, authors=fixture.authors
        )
        await fixture.authors.settled()
        again = await fetch_snapshot(
            "devon/a", ROOT, graphql=graphql, sleep=no_sleep, authors=fixture.authors
        )
        return snapshot, again

    before, after = asyncio.run(look())

    assert (before.status.open_comments, before.status.bot_comments) == (3, 1)
    assert (after.status.open_comments, after.status.bot_comments) == (3, 2)
    assert fixture.labelled == [("devon/a", ROOT)]
    assert [c.author for c in after.facts.review_comments] == ["sam"]


def test_without_labels_the_counts_are_unchanged() -> None:
    node = node_with_threads(thread("c1", AI_BODY), thread("c2", HUMAN_BODY))

    snapshot = asyncio.run(
        fetch_snapshot("devon/a", ROOT, graphql=Graphql(response(node)), sleep=no_sleep)
    )

    assert (snapshot.status.open_comments, snapshot.status.bot_comments) == (2, 0)


def test_the_sdk_model_reads_the_models_json_and_its_cost() -> None:
    seen: dict = {}

    async def query(*, prompt: str, options):
        seen["prompt"] = json.loads(prompt)
        seen["options"] = options
        from claude_agent_sdk import ResultMessage

        yield ResultMessage(
            subtype="success",
            duration_ms=1,
            duration_api_ms=1,
            is_error=False,
            num_turns=1,
            session_id="s",
            total_cost_usd=0.004,
            result='```json\n[{"ref": "2", "label": "AI", "confidence": "High"}, '
            '{"ref": "1", "label": "human", "confidence": "high"}]\n```',
        )

    model = SdkCommentModel(AgentLimits(), workdir=Path("/tmp/none"), query=query)
    first, second = comment("c1", HUMAN_BODY), comment("c2", AI_BODY, login="sam")

    judgement = asyncio.run(model.judge([first, second]))

    assert judgement.cost_usd == 0.004
    assert judgement.answers[first.key].verdict == "human"
    assert judgement.answers[second.key].verdict == "ai"
    assert [entry["login"] for entry in seen["prompt"]] == ["sam", "sam"]
    assert seen["options"].model == AgentLimits().classify_model
    assert seen["options"].tools == []
    assert seen["options"].max_budget_usd == AgentLimits().classify_call_usd


def test_the_sdk_model_raises_on_an_error_result_so_the_comment_stays_human() -> None:
    async def query(*, prompt: str, options):
        from claude_agent_sdk import ResultMessage

        yield ResultMessage(
            subtype="error_max_budget_usd",
            duration_ms=1,
            duration_api_ms=1,
            is_error=True,
            num_turns=1,
            session_id="s",
            total_cost_usd=0.1,
        )

    model = SdkCommentModel(AgentLimits(), workdir=Path("/tmp/none"), query=query)

    try:
        asyncio.run(model.judge([comment("c1", AI_BODY)]))
    except RuntimeError as failure:
        assert "no result" in str(failure)
    else:
        raise AssertionError("expected a failure")
