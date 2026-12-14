"""Draft comments in the Review view and submitting a review from it: the
drafts' store and outdated marking, the GitHub review a branch with a PR gets
(through a fake transport: nothing here reaches GitHub), and a branch with no
PR going through its personal review."""

import json

import httpx
import pytest
from conftest import git
from test_personal_review import Rig, commit, files_of

from toolbelt.ui.github_requests import GithubRequests
from toolbelt.ui.live_status import TrackedBranch


class FakeGithub:
    """Answers GitHub's review endpoints and remembers what it was sent."""

    def __init__(self) -> None:
        self.reviews: list[tuple[str, dict]] = []
        self.fail_with: int | None = None

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/graphql"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "isResolved": True,
                                            "isOutdated": False,
                                            "path": "a.txt",
                                            "line": 1,
                                            "originalLine": 1,
                                            "diffSide": "RIGHT",
                                            "comments": {
                                                "nodes": [
                                                    {
                                                        "author": {"login": "pat"},
                                                        "body": "Why?",
                                                    }
                                                ]
                                            },
                                        }
                                    ]
                                }
                            }
                        }
                    }
                },
            )
        self.reviews.append((request.url.path, json.loads(request.content)))
        if self.fail_with is not None:
            return httpx.Response(self.fail_with, json={"message": "Unprocessable"})
        return httpx.Response(
            200, json={"html_url": "https://github.com/o/r/pull/9#review-1"}
        )


@pytest.fixture
def github() -> FakeGithub:
    return FakeGithub()


@pytest.fixture
def rig(repo, git_remote, github):
    async def token() -> str:
        return "t"

    r = Rig(
        repo,
        git_remote,
        GithubRequests(token=token, transport=httpx.MockTransport(github.handler)),
    )
    from fastapi.testclient import TestClient

    with TestClient(r.app) as client:
        r.client = client  # type: ignore[attr-defined]
        r.events = r.app.state.hub.subscribe()  # type: ignore[attr-defined]
        r.wait_for(lambda: drafts(r)["target"] == "personal", "the personal review")
        yield r


def revisions(r) -> dict:
    return {
        "repo": r.repo_id,
        "branch": "devon/a",
        "base": git("merge-base", "main", "devon/a", cwd=r.repo),
        "head": r.head,
    }


def drafts(r) -> dict:
    # Before the page has the commits, the branch's name stands for them.
    base = git("merge-base", "main", "devon/a", cwd=r.repo)
    return r.client.get(
        "/api/review/comments",
        params={"repo": r.repo_id, "branch": "devon/a", "base": base, "head": r.head},
    ).json()


def comment(
    r,
    path: str = "a.txt",
    side: str = "new",
    start: int = 1,
    end: int = 1,
    body: str = "Why?",
):
    return r.client.post(
        "/api/review/comments",
        json={
            **revisions(r),
            "path": path,
            "side": side,
            "start_line": start,
            "end_line": end,
            "body": body,
        },
    )


def submit(r, verdict: str, summary: str = "", path: str | None = None):
    return r.client.post(
        "/api/review/submit",
        json={**revisions(r), "verdict": verdict, "summary": summary, "path": path},
    )


def next_event(r, state: str) -> dict:
    found: list[dict] = []

    def seen() -> bool:
        while not r.events.empty():
            name, payload = r.events.get_nowait()
            if name == "review_submit" and payload["state"] == state:
                found.append(payload)
        return bool(found)

    r.wait_for(seen, f"a {state} review event")
    return found[0]


def open_the_pr(r) -> None:
    r.has_pr = True
    r.client.portal.call(
        lambda: r.app.state.refresher.snapshot(
            TrackedBranch(repo_id=r.repo_id, branch="devon/a", path=r.repo), max_age=0
        )
    )
    r.wait_for(lambda: drafts(r)["target"] == "pr", "the PR")


def test_a_draft_is_kept_edited_and_deleted(rig):
    r = rig

    added = comment(r, body="  Why?  ")
    assert added.status_code == 200
    assert added.json()["body"] == "Why?"
    assert [(c["path"], c["side"], c["outdated"]) for c in drafts(r)["comments"]] == [
        ("a.txt", "new", False)
    ]

    edited = r.client.patch(
        f"/api/review/comments/{added.json()['id']}", json={"body": "Why not?"}
    )
    assert edited.json()["body"] == "Why not?"
    assert drafts(r)["comments"][0]["body"] == "Why not?"

    assert (
        r.client.delete(f"/api/review/comments/{added.json()['id']}").status_code == 204
    )
    assert drafts(r)["comments"] == []


def test_a_draft_needs_text_and_lines_the_file_has(rig):
    r = rig

    assert comment(r, body=" ").status_code == 409
    too_far = comment(r, start=1, end=9)
    assert too_far.status_code == 409
    assert "no lines 1-9" in too_far.json()["detail"]
    assert comment(r, path="a.txt", side="file", start=0, end=0).status_code == 200


def test_a_draft_is_outdated_when_its_lines_changed_and_not_when_they_did_not(rig):
    r = rig
    commit(r.repo, "a.txt", "one\ntwo\n", "Grow a")
    same = comment(r, start=1, end=1).json()
    changed = comment(r, start=2, end=2).json()
    assert [c["outdated"] for c in drafts(r)["comments"]] == [False, False]

    commit(r.repo, "a.txt", "one\nTWO\n", "Edit line 2")

    by_id = {c["id"]: c["outdated"] for c in drafts(r)["comments"]}
    assert by_id == {same["id"]: False, changed["id"]: True}

    commit(r.repo, "a.txt", "zero\none\nTWO\n", "Move the lines down")

    assert {c["id"]: c["outdated"] for c in drafts(r)["comments"]}[same["id"]] is True


def test_the_pr_review_has_the_inline_comments_and_the_rest_in_its_body(rig, github):
    r = rig
    open_the_pr(r)
    comment(r, start=1, end=1, body="Why?")
    comment(r, path="b.txt", side="file", start=0, end=0, body="Whole file note")

    response = submit(r, "request_changes", "Please look.")

    assert response.status_code == 202
    done = next_event(r, "done")
    assert done["url"] == "https://github.com/o/r/pull/9#review-1"
    ((path, sent),) = github.reviews
    assert path == "/repos/o/r/pulls/9/reviews"
    assert sent["event"] == "REQUEST_CHANGES"
    assert sent["commit_id"] == r.head
    assert sent["comments"] == [
        {"path": "a.txt", "body": "Why?", "line": 1, "side": "RIGHT"}
    ]
    assert sent["body"] == "Please look.\n\nb.txt (file): Whole file note"
    assert drafts(r)["comments"] == []


def test_a_range_is_sent_with_its_start(rig, github):
    r = rig
    open_the_pr(r)
    commit(r.repo, "a.txt", "one\ntwo\nthree\n", "Grow a")
    comment(r, start=2, end=3, body="Range")

    submit(r, "comment")
    next_event(r, "done")

    ((_, sent),) = github.reviews
    assert sent["comments"] == [
        {
            "path": "a.txt",
            "body": "Range",
            "line": 3,
            "side": "RIGHT",
            "start_line": 2,
            "start_side": "RIGHT",
        }
    ]


def test_approving_needs_nothing_and_commenting_needs_something(rig, github):
    r = rig
    open_the_pr(r)

    empty = submit(r, "comment")

    assert empty.status_code == 409
    assert "summary or add a comment" in empty.json()["detail"]
    assert submit(r, "approve").status_code == 202
    next_event(r, "done")
    assert github.reviews[0][1]["event"] == "APPROVE"


def test_a_review_github_refuses_keeps_the_drafts_and_says_why(rig, github):
    r = rig
    open_the_pr(r)
    comment(r)
    github.fail_with = 422

    assert submit(r, "comment", "Hi").status_code == 202

    failed = next_event(r, "failed")
    assert "422" in failed["reason"]
    assert len(drafts(r)["comments"]) == 1
    assert drafts(r)["submitting"] is None


def test_the_prs_existing_threads_are_listed(rig):
    r = rig
    open_the_pr(r)

    threads = r.client.get(
        "/api/review/threads", params={"repo": r.repo_id, "branch": "devon/a"}
    ).json()

    assert threads["threads"] == [
        {
            "path": "a.txt",
            "line": 1,
            "side": "new",
            "resolved": True,
            "outdated": False,
            "comments": [{"author": "pat", "body": "Why?"}],
        }
    ]


def test_a_branch_with_no_pr_has_changes_requested_through_its_personal_review(
    rig, github
):
    r = rig
    comment(r, path="a.txt", body="Rename this")

    assert submit(r, "request_changes", "Almost.").status_code == 202

    next_event(r, "done")
    assert github.reviews == []
    state = files_of(r)["a.txt"]
    assert state.state == "changes_requested"
    assert state.note == "Almost.\n\na.txt:1: Rename this"
    assert files_of(r)["b.txt"].state == "unreviewed"
    assert drafts(r)["comments"] == []


def test_changes_requested_without_comments_go_to_the_file_in_view(rig):
    r = rig

    assert submit(r, "request_changes", "Nope.").status_code == 202
    assert "which file" in next_event(r, "failed")["reason"]

    assert submit(r, "request_changes", "Nope.", path="b.txt").status_code == 202
    next_event(r, "done")
    assert files_of(r)["b.txt"].note == "Nope."


def test_approving_a_branch_with_no_pr_approves_every_file_and_opens_the_pr(rig):
    r = rig
    comment(r, body="Fine, though")

    assert submit(r, "approve", "Good.").status_code == 202

    next_event(r, "done")
    r.wait_for(lambda: r.opened == [("devon/a", "main")], "the PR to be opened")


def test_a_comment_cannot_be_posted_without_a_pr(rig):
    response = submit(rig, "comment", "Hi")

    assert response.status_code == 409
    assert "nowhere to post a comment" in response.json()["detail"]


def test_a_branch_that_is_neither_has_nowhere_to_submit(rig):
    r = rig
    other = r.client.get(
        "/api/review/comments",
        params={
            "repo": r.repo_id,
            "branch": "nope",
            "base": revisions(r)["base"],
            "head": r.head,
        },
    ).json()

    assert other["target"] == "none"
    assert "nowhere to submit" in other["reason"]
