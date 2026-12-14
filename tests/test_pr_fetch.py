"""The UI's single-call PR lookup: GraphQL response -> status + facts.

The `gh` call is the injected ``graphql`` runner, so these tests feed canned
responses and count calls; nothing reaches GitHub.
"""

import asyncio
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from toolbelt.git.stack.status import CiState, PrState, ReviewState
from toolbelt.ui import pr_activity as pa
from toolbelt.ui.next_action import next_action
from toolbelt.ui.pr_fetch import NO_SNAPSHOT, PR_QUERY, fetch_snapshot, parse_snapshot

ROOT = Path("/repo")


def pr_node(**overrides) -> dict:
    node = {
        "number": 42,
        "url": "https://github.com/o/r/pull/42",
        "title": "Add the thing",
        "state": "OPEN",
        "isDraft": False,
        "createdAt": "2026-10-01T09:00:00Z",
        "mergedAt": None,
        "closedAt": None,
        "headRefOid": "c3c3c3c",
        "baseRefName": "main",
        "mergeable": "MERGEABLE",
        "reviewDecision": None,
        "additions": 120,
        "deletions": 4,
        "author": {"login": "devon"},
        "reviewRequests": {"nodes": []},
        "reviewThreads": {"nodes": []},
        "reviews": {"nodes": []},
        "head": {
            "nodes": [
                {
                    "commit": {
                        "statusCheckRollup": {
                            "state": "SUCCESS",
                            "contexts": {
                                "nodes": [
                                    {
                                        "__typename": "CheckRun",
                                        "conclusion": "SUCCESS",
                                        "status": "COMPLETED",
                                    }
                                ]
                            },
                        }
                    }
                }
            ]
        },
        "recent": {"nodes": []},
        "timelineItems": {"nodes": []},
    }
    node.update(overrides)
    return node


def response(*nodes: dict) -> dict:
    return {"data": {"repository": {"pullRequests": {"nodes": list(nodes)}}}}


class Graphql:
    """A ``GraphqlRunner`` replaying canned responses, recording its calls."""

    def __init__(self, *responses: dict) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[str, Path]] = []

    async def __call__(self, branch: str, root: Path) -> dict:
        self.calls.append((branch, root))
        return self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]


async def no_sleep(_seconds: float) -> None:
    return None


def fetch(graphql: Graphql):
    return asyncio.run(fetch_snapshot("devon/a", ROOT, graphql=graphql, sleep=no_sleep))


def test_no_pr_is_one_call_and_an_empty_snapshot():
    graphql = Graphql(response())

    snapshot = fetch(graphql)

    assert snapshot == NO_SNAPSHOT
    assert graphql.calls == [("devon/a", ROOT)]


def test_one_call_returns_the_status_the_table_shows():
    node = pr_node(
        reviewDecision="APPROVED",
        reviewThreads={
            "nodes": [
                {"isResolved": False, "comments": {"nodes": []}},
                {"isResolved": True, "comments": {"nodes": []}},
            ]
        },
        mergeable="CONFLICTING",
    )
    graphql = Graphql(response(node))

    snapshot = fetch(graphql)

    assert len(graphql.calls) == 1
    status = snapshot.status
    assert status.pr is PrState.OPEN
    assert status.ci is CiState.SUCCESS
    assert status.review is ReviewState.APPROVED
    assert status.url == "https://github.com/o/r/pull/42"
    assert status.open_comments == 1
    assert status.has_conflicts


def _thread(*, resolved: bool, typename: str, login: str, body: str = "") -> dict:
    return {
        "isResolved": resolved,
        "comments": {
            "nodes": [
                {
                    "author": {"__typename": typename, "login": login},
                    "body": body,
                    "url": f"https://github.com/o/r/pull/42#discussion_{login}",
                }
            ]
        },
    }


def test_unresolved_threads_a_bot_started_are_counted_apart_from_a_persons():
    node = pr_node(
        reviewThreads={
            "nodes": [
                _thread(
                    resolved=False,
                    typename="Bot",
                    login="copilot-pull-request-reviewer",
                ),
                _thread(resolved=False, typename="User", login="sam"),
                _thread(resolved=False, typename="User", login="Copilot"),
                _thread(
                    resolved=True, typename="Bot", login="copilot-pull-request-reviewer"
                ),
                {"isResolved": False, "comments": {"nodes": []}},
            ]
        }
    )

    status = fetch(Graphql(response(node))).status

    assert status.open_comments == 4
    assert status.bot_comments == 2


def _answered(
    *, by: str, at: str, typename: str = "User", first: str = "sam", resolved=False
) -> dict:
    """A thread ``first`` started whose last comment ``by`` wrote at ``at``."""
    thread = _thread(resolved=resolved, typename="User", login=first)
    thread["last"] = {
        "nodes": [{"author": {"__typename": typename, "login": by}, "createdAt": at}]
    }
    return thread


def replied_at_of(*threads: dict):
    node = pr_node(reviewThreads={"nodes": list(threads)})
    return fetch(Graphql(response(node))).status.replied_at


def test_threads_whose_last_comment_is_the_authors_carry_the_newest_reply_time():
    replied = replied_at_of(
        _answered(by="devon", at="2026-10-02T10:00:00Z"),
        _answered(by="Devon", at="2026-10-03T10:00:00Z"),
        _answered(by="sam", at="2026-10-04T10:00:00Z", resolved=True),
    )

    assert replied == datetime(2026, 10, 3, 10, 0, tzinfo=UTC)


def test_a_thread_whose_last_comment_is_someone_elses_is_not_replied():
    assert (
        replied_at_of(
            _answered(by="devon", at="2026-10-02T10:00:00Z"),
            _answered(by="sam", at="2026-10-03T10:00:00Z"),
        )
        is None
    )


def test_a_bot_thread_the_author_answered_counts_and_one_left_unanswered_does_not():
    bot_thread = _thread(resolved=False, typename="Bot", login="copilot")
    bot_thread["last"] = {
        "nodes": [{"author": {"login": "devon"}, "createdAt": "2026-10-02T10:00:00Z"}]
    }
    assert replied_at_of(bot_thread) == datetime(2026, 10, 2, 10, 0, tzinfo=UTC)

    bot_thread["last"] = {
        "nodes": [
            {
                "author": {"__typename": "Bot", "login": "copilot"},
                "createdAt": "2026-10-02T10:00:00Z",
            }
        ]
    }
    assert replied_at_of(bot_thread) is None


def test_no_unresolved_thread_is_not_a_reply():
    assert replied_at_of() is None
    assert (
        replied_at_of(_answered(by="devon", at="2026-10-02T10:00:00Z", resolved=True))
        is None
    )


def test_the_query_asks_for_each_threads_last_comment_author_and_time():
    assert (
        "last: comments(last: 1) { nodes { author { login } createdAt } }" in PR_QUERY
    )


@pytest.mark.parametrize(
    ("contexts", "expected"),
    [
        ([{"conclusion": "FAILURE", "status": "COMPLETED"}], CiState.FAILED),
        ([{"conclusion": None, "status": "IN_PROGRESS"}], CiState.RUNNING),
        ([{"state": "ERROR"}], CiState.FAILED),
        ([{"state": "PENDING"}], CiState.RUNNING),
        (
            [{"conclusion": "SUCCESS", "status": "COMPLETED"}, {"state": "SUCCESS"}],
            CiState.SUCCESS,
        ),
    ],
)
def test_ci_state_comes_from_the_head_commits_check_contexts(contexts, expected):
    node = pr_node(
        head={
            "nodes": [
                {
                    "commit": {
                        "statusCheckRollup": {
                            "state": "X",
                            "contexts": {
                                "nodes": [{"__typename": "x", **c} for c in contexts]
                            },
                        }
                    }
                }
            ]
        }
    )

    assert parse_snapshot(response(node)).status.ci is expected


def run_check(
    name, conclusion, *, workflow="PR pipeline", at="2026-10-22T02:48:36Z", run=1
):
    return {
        "__typename": "CheckRun",
        "name": name,
        "conclusion": conclusion,
        "status": "COMPLETED",
        "startedAt": at,
        "checkSuite": {
            "workflowRun": {
                "databaseId": run,
                "createdAt": at,
                "workflow": {"name": workflow},
            }
        },
    }


def ci_of(*contexts):
    node = pr_node(
        head={
            "nodes": [
                {
                    "commit": {
                        "statusCheckRollup": {
                            "state": "FAILURE",
                            "contexts": {"nodes": list(contexts)},
                        }
                    }
                }
            ]
        }
    )
    return parse_snapshot(response(node)).status.ci


def test_the_query_asks_for_what_the_dedupe_of_runs_reads():
    """``current_contexts`` reads each check run's workflow and its run's time:
    without them in the query nothing is superseded and old failures count."""
    from toolbelt.ui.pr_fetch import PR_QUERY

    for needed in ("workflowRun", "databaseId", "createdAt", "workflow {", "startedAt"):
        assert needed in PR_QUERY


def test_a_newer_run_of_a_workflow_supersedes_the_failures_of_its_earlier_runs():
    earlier = "2026-10-22T02:48:36Z"
    later = "2026-10-22T13:56:02Z"

    ci = ci_of(
        run_check("Integration tests status", "FAILURE", at=earlier, run=1),
        run_check("Coverage report", "CANCELLED", at=earlier, run=1),
        run_check("Integration tests status", "SUCCESS", at=later, run=2),
    )

    assert (
        ci is CiState.SUCCESS
    )  # the cancelled check has no newer one, but its run does


def test_a_failure_in_the_newest_run_still_fails():
    ci = ci_of(
        run_check("build", "SUCCESS", at="2026-10-22T02:48:36Z", run=1),
        run_check("build", "FAILURE", at="2026-10-22T13:56:02Z", run=2),
    )

    assert ci is CiState.FAILED


def test_a_workflows_runs_are_judged_apart_from_other_workflows():
    ci = ci_of(
        run_check("lint", "FAILURE", workflow="Lint", run=1),
        run_check(
            "build", "SUCCESS", workflow="PR pipeline", run=2, at="2026-10-22T13:56:02Z"
        ),
    )

    assert ci is CiState.FAILED


def test_a_newer_run_in_progress_replaces_an_earlier_failure():
    running = {
        **run_check("build", None, at="2026-10-22T13:56:02Z", run=2),
        "status": "IN_PROGRESS",
    }

    ci = ci_of(run_check("build", "FAILURE", run=1), running)

    assert ci is CiState.RUNNING


def test_every_job_of_the_newest_run_counts_even_when_they_share_a_name():
    at = "2026-10-22T13:56:02Z"

    ci = ci_of(
        run_check("Integration tests", "SUCCESS", at=at, run=2),
        run_check("Integration tests", "FAILURE", at=at, run=2),
    )

    assert ci is CiState.FAILED


def test_a_check_run_with_no_workflow_counts_once_the_newest_by_name():
    older = {
        "__typename": "CheckRun",
        "name": "x",
        "conclusion": "FAILURE",
        "status": "COMPLETED",
        "startedAt": "2026-10-22T01:00:00Z",
        "checkSuite": {"workflowRun": None},
    }
    newer = {**older, "conclusion": "SUCCESS", "startedAt": "2026-10-22T02:00:00Z"}

    assert ci_of(older, newer) is CiState.SUCCESS
    assert ci_of(newer, older) is CiState.SUCCESS


def test_no_checks_is_no_ci():
    node = pr_node(head={"nodes": [{"commit": {"statusCheckRollup": None}}]})

    assert parse_snapshot(response(node)).status.ci is CiState.NONE


def test_a_thread_a_person_posted_that_says_an_ai_wrote_it_is_a_bot_comment():
    node = pr_node(
        reviewThreads={
            "nodes": [
                _thread(
                    resolved=False,
                    typename="User",
                    login="wiggzz",
                    body="**Codex (AI) review:** This reports the result of the whole workflow.",
                ),
                _thread(
                    resolved=False, typename="User", login="sam", body="Why a set here?"
                ),
                _thread(
                    resolved=True,
                    typename="User",
                    login="wiggzz",
                    body="**Codex (AI) review:** already resolved",
                ),
            ]
        }
    )

    status = fetch(Graphql(response(node))).status

    assert status.open_comments == 2
    assert status.bot_comments == 1  # the person's own thread is not


def test_the_query_asks_for_the_first_comments_body_to_tell_who_wrote_it():
    import re

    from toolbelt.ui.pr_fetch import PR_QUERY

    assert re.search(
        r"reviewThreads\(first: 100\) \{ nodes \{ isResolved comments\(first: 1\) "
        r"\{ nodes \{ id authorAssociation author \{ __typename login \} body url \}",
        PR_QUERY,
    )


def test_review_submission_bodies_are_displayed_without_counting_as_open_threads():
    node = pr_node(
        reviewThreads={
            "nodes": [_thread(resolved=False, typename="User", login="lee")]
        },
        reviews={
            "nodes": [
                {
                    "url": "https://github.com/o/r/pull/42#r",
                    "submittedAt": "2026-10-02T08:00:00Z",
                    "body": "Looks good to me.",
                    "author": {"__typename": "User", "login": "sam"},
                },
                {
                    "url": "https://github.com/o/r/pull/42#r",
                    "submittedAt": "2026-10-02T09:00:00Z",
                    "body": "Automated review.",
                    "author": {"__typename": "Bot", "login": "reviewer[bot]"},
                },
                {
                    "url": "https://github.com/o/r/pull/42#r",
                    "submittedAt": "2026-10-02T10:00:00Z",
                    "body": "   ",
                    "author": {"__typename": "User", "login": "lee"},
                },
            ]
        },
    )

    snapshot = parse_snapshot(response(node))

    assert snapshot.status.open_comments == 1
    assert snapshot.status.bot_comments == 0
    assert snapshot.facts is not None
    assert [(item.author, item.body) for item in snapshot.facts.review_submissions] == [
        ("sam", "Looks good to me.")
    ]

    body_only = parse_snapshot(response(pr_node(reviews=node["reviews"])))
    assert body_only.status.open_comments == 0
    assert next_action(body_only.status, None).kind != "resolve_comments"


def test_the_query_fetches_review_submission_body_and_author_type():
    from toolbelt.ui.pr_fetch import PR_QUERY

    assert (
        "reviews(last: 100) { nodes { state submittedAt body url author { __typename login } } }"
        in PR_QUERY
    )


def test_requested_reviewers_may_be_users_or_teams():
    node = pr_node(
        reviewRequests={
            "nodes": [
                {"requestedReviewer": {"__typename": "User", "login": "sam"}},
                {"requestedReviewer": {"__typename": "Team", "name": "core"}},
            ]
        }
    )

    snapshot = parse_snapshot(response(node))

    assert snapshot.status.review is ReviewState.REQUESTED
    assert snapshot.facts is not None
    assert snapshot.facts.requested_reviewers == ("sam", "core")


def test_facts_carry_the_pr_and_its_timeline_in_time_order():
    node = pr_node(
        state="MERGED",
        mergedAt="2026-10-03T12:00:00Z",
        timelineItems={
            "nodes": [
                {
                    "__typename": "MergedEvent",
                    "createdAt": "2026-10-03T12:00:00Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "PullRequestCommit",
                    "commit": {
                        "oid": "a1a1a1a2b2",
                        "messageHeadline": "Add it",
                        "committedDate": "2026-10-01T09:30:00Z",
                        "author": {"user": {"login": "devon"}, "name": "Devon"},
                        "statusCheckRollup": {"state": "FAILURE"},
                    },
                },
                {
                    "__typename": "PullRequestReview",
                    "submittedAt": "2026-10-02T08:00:00Z",
                    "state": "APPROVED",
                    "author": {"login": "sam"},
                },
                {
                    "__typename": "PullRequestReview",
                    "submittedAt": None,  # a draft review nobody has seen
                    "state": "PENDING",
                    "author": {"login": "lee"},
                },
            ]
        },
        recent={
            "nodes": [
                {
                    "commit": {
                        "oid": "c3c3c3c",
                        "statusCheckRollup": {"state": "SUCCESS"},
                    }
                },
                {"commit": {"oid": "d4d4d4d", "statusCheckRollup": None}},
            ]
        },
    )

    facts = parse_snapshot(response(node)).facts

    assert facts is not None
    assert (facts.number, facts.title, facts.author) == (42, "Add the thing", "devon")
    assert facts.state == "MERGED"
    assert (facts.additions, facts.deletions) == (120, 4)
    assert facts.created_at == datetime(2026, 10, 1, 9, 0, tzinfo=UTC)
    assert facts.merged_at == datetime(2026, 10, 3, 12, 0, tzinfo=UTC)
    assert [(i.kind, i.actor) for i in facts.items] == [
        (pa.COMMIT, "devon"),
        (pa.REVIEW, "sam"),
        (pa.MERGED, "devon"),
    ]
    commit, review, _ = facts.items
    assert commit.detail == "a1a1a1a Add it"
    assert (commit.oid, commit.ci) == ("a1a1a1a2b2", "FAILURE")
    assert review.detail == "approved"
    assert facts.commit_rollups == (("c3c3c3c", "SUCCESS"), ("d4d4d4d", None))


def test_review_request_events_name_the_reviewer():
    node = pr_node(
        timelineItems={
            "nodes": [
                {
                    "__typename": "ReviewRequestedEvent",
                    "createdAt": "2026-10-01T10:00:00Z",
                    "actor": {"login": "devon"},
                    "requestedReviewer": {"__typename": "User", "login": "sam"},
                },
                {
                    "__typename": "ReviewRequestRemovedEvent",
                    "createdAt": "2026-10-01T11:00:00Z",
                    "actor": {"login": "devon"},
                    "requestedReviewer": {"__typename": "Team", "name": "core"},
                },
                {
                    "__typename": "ReadyForReviewEvent",
                    "createdAt": "2026-10-01T12:00:00Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "ConvertToDraftEvent",
                    "createdAt": "2026-10-01T13:00:00Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "ClosedEvent",
                    "createdAt": "2026-10-01T14:00:00Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "ReopenedEvent",
                    "createdAt": "2026-10-01T15:00:00Z",
                    "actor": {"login": "devon"},
                },
            ]
        }
    )

    facts = parse_snapshot(response(node)).facts

    assert facts is not None
    assert [(i.kind, i.subject) for i in facts.items] == [
        (pa.REVIEW_REQUESTED, "sam"),
        (pa.REVIEW_REQUEST_REMOVED, "core"),
        (pa.READY_FOR_REVIEW, ""),
        (pa.CONVERTED_TO_DRAFT, ""),
        (pa.CLOSED, ""),
        (pa.REOPENED, ""),
    ]


def test_mergeable_unknown_is_retried_until_it_settles():
    graphql = Graphql(
        response(pr_node(mergeable="UNKNOWN")),
        response(pr_node(mergeable="UNKNOWN")),
        response(pr_node(mergeable="CONFLICTING")),
    )

    snapshot = fetch(graphql)

    assert len(graphql.calls) == 3
    assert snapshot.status.has_conflicts


def test_a_merged_pr_is_not_retried_for_mergeable():
    graphql = Graphql(response(pr_node(state="MERGED", mergeable="UNKNOWN")))

    fetch(graphql)

    assert len(graphql.calls) == 1


def test_a_commits_completion_time_is_its_latest_completed_suite():
    def commit_with(suites):
        return pr_node(
            timelineItems={
                "nodes": [
                    {
                        "__typename": "PullRequestCommit",
                        "commit": {
                            "oid": "a1a1a1a2b2",
                            "messageHeadline": "Add it",
                            "committedDate": "2026-10-01T09:30:00Z",
                            "author": {"user": {"login": "devon"}, "name": "Devon"},
                            "statusCheckRollup": {"state": "FAILURE"},
                            "checkSuites": {"nodes": suites},
                        },
                    }
                ]
            }
        )

    def done(suites):
        payload = {
            "data": {"repository": {"pullRequests": {"nodes": [commit_with(suites)]}}}
        }
        facts = parse_snapshot(payload).facts
        assert facts is not None
        return facts.items[0].ci_done

    finished = [
        {"status": "COMPLETED", "updatedAt": "2026-10-01T09:40:00Z"},
        {"status": "COMPLETED", "updatedAt": "2026-10-01T09:55:00Z"},
    ]
    assert done(finished) == datetime(2026, 10, 1, 9, 55, tzinfo=UTC)
    # One suite still running: not complete yet. And no suites: unknown.
    assert done([*finished, {"status": "IN_PROGRESS", "updatedAt": "x"}]) is None
    assert done([]) is None


def test_the_query_asks_for_everything_the_derivations_need():
    assert "checkSuites" in PR_QUERY
    for needed in (
        "headRefName: $branch",
        "reviewThreads",
        "reviewRequests",
        "ReadyForReviewEvent",
        "ConvertToDraftEvent",
        "ReviewRequestedEvent",
        "ReviewRequestRemovedEvent",
        "PullRequestReview",
        "PullRequestCommit",
        "MergedEvent",
        "ClosedEvent",
        "ReopenedEvent",
        "statusCheckRollup",
        "mergeable",
        "headRefOid",
        "baseRefName",
    ):
        assert needed in PR_QUERY, needed


def test_responses_are_plain_json_round_trippable():
    # Guards the fixtures themselves: the runner returns parsed JSON.
    assert json.loads(json.dumps(response(pr_node())))


# ---- shapes seen in a real GitHub response (validation fixture repo) ---------


def test_a_merge_also_records_a_closed_event_which_is_not_a_second_ending():
    # Real payload shape: MergedEvent and ClosedEvent at the same second.
    node = pr_node(
        state="MERGED",
        mergedAt="2026-10-01T09:00:56Z",
        closedAt="2026-10-01T09:00:56Z",
        mergeable="UNKNOWN",
        head={"nodes": [{"commit": {"statusCheckRollup": None}}]},
        timelineItems={
            "nodes": [
                {
                    "__typename": "PullRequestCommit",
                    "commit": {
                        "oid": "07d9986",
                        "messageHeadline": "add it",
                        "committedDate": "2026-10-01T09:00:49Z",
                        "author": {"user": {"login": "devon"}, "name": "Devon"},
                        "statusCheckRollup": None,
                    },
                },
                {
                    "__typename": "MergedEvent",
                    "createdAt": "2026-10-01T09:00:56Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "ClosedEvent",
                    "createdAt": "2026-10-01T09:00:56Z",
                    "actor": {"login": "devon"},
                },
            ]
        },
    )

    snapshot = parse_snapshot(response(node))

    assert snapshot.facts is not None
    assert [item.kind for item in snapshot.facts.items] == [pa.COMMIT, pa.MERGED]
    assert snapshot.status.pr is PrState.MERGED


def test_a_pr_closed_and_later_merged_keeps_its_real_close():
    node = pr_node(
        state="MERGED",
        timelineItems={
            "nodes": [
                {
                    "__typename": "ClosedEvent",
                    "createdAt": "2026-10-02T09:00:00Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "ReopenedEvent",
                    "createdAt": "2026-10-03T09:00:00Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "MergedEvent",
                    "createdAt": "2026-10-04T09:00:00Z",
                    "actor": {"login": "devon"},
                },
                {
                    "__typename": "ClosedEvent",
                    "createdAt": "2026-10-04T09:00:00Z",
                    "actor": {"login": "devon"},
                },
            ]
        },
    )

    facts = parse_snapshot(response(node)).facts

    assert facts is not None
    assert [item.kind for item in facts.items] == [pa.CLOSED, pa.REOPENED, pa.MERGED]


def _review(login: str, body: str, *, typename: str = "User") -> dict:
    return {
        "submittedAt": "2026-10-02T08:00:00Z",
        "body": body,
        "url": f"https://github.com/o/r/pull/42#review-{login}",
        "author": {"__typename": typename, "login": login},
    }


def _comments_of(**overrides) -> list[tuple[str, str, str]]:
    facts = parse_snapshot(response(pr_node(state="MERGED", **overrides))).facts
    assert facts is not None
    return [(c.kind, c.author, c.body) for c in facts.review_comments]


def test_a_body_only_copilot_review_is_not_a_comment_to_acknowledge():
    # The shape of the Copilot review on #1945: a body, no inline threads. The
    # UI does not treat a bot's review body as a comment.
    assert (
        _comments_of(
            reviews={
                "nodes": [
                    _review(
                        "copilot-pull-request-reviewer",
                        "Needs a closer look: the retry never gives up.",
                        typename="Bot",
                    ),
                    _review("wiggzz", "**Codex (AI) review:** a nit"),
                ]
            }
        )
        == []
    )


def test_a_humans_review_body_is_a_comment_to_acknowledge_even_on_an_approval():
    # Approval or not: the card already shows a person's review body.
    assert _comments_of(
        reviews={"nodes": [_review("sam", "Looks good, one nit.")]}
    ) == [("review", "sam", "Looks good, one nit.")]


def test_a_review_body_with_no_words_is_not_a_comment_to_acknowledge():
    # An approval that is only an emoji, a shortcode or punctuation says nothing
    # to read; one with words around the emoji still does.
    assert _comments_of(
        reviews={
            "nodes": [
                _review("alan", "\U0001f9ea :shipit: "),
                _review("devon", "."),
                _review("sam", ":shipit: this is great! TY!"),
            ]
        }
    ) == [("review", "sam", ":shipit: this is great! TY!")]


def test_an_unresolved_human_thread_is_a_comment_but_resolved_and_bot_threads_are_not():
    found = _comments_of(
        reviewThreads={
            "nodes": [
                _thread(
                    resolved=False, typename="User", login="lee", body="Why a set?"
                ),
                _thread(resolved=True, typename="User", login="lee", body="done"),
                _thread(
                    resolved=False,
                    typename="Bot",
                    login="copilot-pull-request-reviewer",
                    body="Consider X",
                ),
                _thread(
                    resolved=False,
                    typename="User",
                    login="wiggzz",
                    body="**Codex (AI) review:** nit",
                ),
                {"isResolved": False, "comments": {"nodes": []}},
            ]
        }
    )

    assert found == [("thread", "lee", "Why a set?")]


def test_conversation_comments_are_never_comments_to_acknowledge():
    # github-actions' coverage report, fa-assistant's environment notice, a
    # person's remark: the PR query does not even ask for them.
    from toolbelt.ui.pr_fetch import PR_QUERY

    # (Only the review threads ask for comments: a thread's first and last.)
    assert "comments" not in re.sub(r"reviewThreads\(.*\n", "", PR_QUERY)
    assert _comments_of(comments={"nodes": [{"body": "Coverage: 91%"}]}) == []


def test_review_comments_survive_the_cached_lookup_round_trip():
    from toolbelt.ui.pr_activity import facts_from_dict, facts_to_dict

    facts = parse_snapshot(
        response(
            pr_node(
                state="MERGED",
                reviews={"nodes": [_review("sam", "Look again.")]},
            )
        )
    ).facts
    assert facts is not None

    assert (
        facts_from_dict(facts_to_dict(facts)).review_comments == facts.review_comments
    )
    assert len(facts.review_comments) == 1


def _decided(*reviews: tuple[str, str], decision=None, typename="User"):
    nodes = [
        {
            "state": state,
            "submittedAt": f"2026-10-02T0{at}:00:00Z",
            "body": "",
            "url": "u",
            "author": {"__typename": typename, "login": login},
        }
        for at, (login, state) in enumerate(reviews)
    ]
    node = pr_node(reviews={"nodes": nodes}, reviewDecision=decision)
    return parse_snapshot(response(node)).status.review.value


def test_an_approval_counts_when_the_repo_leaves_the_review_decision_empty():
    assert _decided(("sam", "APPROVED")) == "approved"


def test_a_later_comment_does_not_undo_an_approval_but_a_change_request_does():
    assert _decided(("sam", "APPROVED"), ("sam", "COMMENTED")) == "approved"
    assert _decided(("sam", "APPROVED"), ("sam", "CHANGES_REQUESTED")) == "reviewed"
    assert _decided(("sam", "CHANGES_REQUESTED"), ("sam", "APPROVED")) == "approved"
    assert _decided(("sam", "APPROVED"), ("sam", "DISMISSED")) == "none"


def test_one_change_request_outweighs_another_persons_approval():
    assert _decided(("sam", "APPROVED"), ("kim", "CHANGES_REQUESTED")) == "reviewed"


def test_a_bot_approval_or_a_plain_comment_is_not_an_approval():
    assert (
        _decided(("copilot-pull-request-reviewer", "APPROVED"), typename="Bot")
        == "none"
    )
    assert _decided(("sam", "COMMENTED")) == "none"


def test_githubs_own_review_decision_is_kept_when_it_has_one():
    assert _decided(("sam", "APPROVED"), decision="REVIEW_REQUIRED") == "none"
    assert _decided(decision="APPROVED") == "approved"


def gated_node(
    *,
    reported=("Analyze (actions)",),
    required=("Analyze (actions)", "check"),
    suites=("SUCCESS", "ACTION_REQUIRED"),
    state="OPEN",
    protection=False,
    total=None,
) -> dict:
    """A PR whose reported checks all passed, with ``required`` named by a
    ruleset (or, with ``protection``, by the branch protection rule)."""
    checks = [{"context": name} for name in required]
    base = (
        {
            "branchProtectionRule": {"requiredStatusChecks": checks},
            "rules": {"nodes": []},
        }
        if protection
        else {
            "branchProtectionRule": None,
            "rules": {
                "nodes": [
                    {"parameters": {}},
                    {"parameters": {"requiredStatusChecks": checks}},
                ]
            },
        }
    )
    return pr_node(
        state=state,
        baseRef=base,
        head={
            "nodes": [
                {
                    "commit": {
                        "statusCheckRollup": {
                            "state": "SUCCESS",
                            "contexts": {
                                "totalCount": len(reported) if total is None else total,
                                "nodes": [
                                    run_check(name, "SUCCESS") for name in reported
                                ],
                            },
                        },
                        "checkSuites": {
                            "nodes": [{"conclusion": value} for value in suites]
                        },
                    }
                }
            ]
        },
    )


def test_a_run_awaiting_approval_with_a_required_check_missing_is_not_passed():
    snapshot = parse_snapshot(response(gated_node()))

    assert snapshot.status.ci is CiState.WAITING_FOR_APPROVAL
    assert snapshot.facts is not None
    assert snapshot.facts.head_ci_gap is CiState.WAITING_FOR_APPROVAL


def test_a_required_check_that_never_reported_is_not_run():
    node = gated_node(suites=("SUCCESS",))

    assert parse_snapshot(response(node)).status.ci is CiState.NOT_RUN


def test_the_branch_protection_rules_required_checks_count_too():
    node = gated_node(suites=("SUCCESS",), protection=True)

    assert parse_snapshot(response(node)).status.ci is CiState.NOT_RUN


def test_an_optional_run_awaiting_approval_does_not_hold_a_pr_whose_required_checks_reported():
    node = gated_node(reported=("Analyze (actions)", "check"))

    assert parse_snapshot(response(node)).status.ci is CiState.SUCCESS


def test_a_run_awaiting_approval_counts_when_the_required_checks_are_not_known():
    node = gated_node(required=())

    assert parse_snapshot(response(node)).status.ci is CiState.WAITING_FOR_APPROVAL


def test_a_failing_or_running_check_outranks_the_gap():
    node = gated_node()
    node["head"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"]["nodes"].append(
        run_check("lint", "FAILURE")
    )

    assert parse_snapshot(response(node)).status.ci is CiState.FAILED


def test_the_gap_is_not_judged_for_a_merged_pr_or_a_truncated_context_list():
    assert parse_snapshot(response(gated_node(state="MERGED"))).status.ci is (
        CiState.SUCCESS
    )
    assert parse_snapshot(response(gated_node(total=150))).status.ci is (
        CiState.SUCCESS
    )


def test_the_gap_survives_the_cached_lookup_round_trip():
    facts = parse_snapshot(response(gated_node())).facts
    assert facts is not None

    assert pa.facts_from_dict(pa.facts_to_dict(facts)).head_ci_gap is (
        CiState.WAITING_FOR_APPROVAL
    )


def test_the_query_asks_for_the_required_checks_and_the_head_commits_suites():
    assert "requiredStatusChecks { context }" in PR_QUERY
    assert "checkSuites(first: 100) { nodes { conclusion } }" in PR_QUERY


def _asked_again(*logins: str, **overrides):
    reviews = {
        "nodes": [
            {
                "state": "CHANGES_REQUESTED",
                "submittedAt": "2026-10-02T00:00:00Z",
                "body": "",
                "url": "u",
                "author": {"__typename": "User", "login": "sam"},
            }
        ]
    }
    requests = {
        "nodes": [
            {"requestedReviewer": {"__typename": "User", "login": who}}
            for who in logins
        ]
    }
    node = pr_node(
        reviews=reviews,
        reviewRequests=requests,
        reviewDecision="CHANGES_REQUESTED",
        **overrides,
    )
    return parse_snapshot(response(node)).status.review.value


def test_changes_requested_by_someone_asked_to_review_again_waits_for_them():
    assert _asked_again("sam") == "requested"


def test_changes_requested_stays_while_one_requester_was_not_asked_again():
    assert _asked_again("kim") == "reviewed"
    assert _asked_again() == "reviewed"
