"""Comments in the Review view and submitting a review from it: each comment
sent to an agent (through a fake session: no agent runs), outdated marking, the
PR's existing threads (through a fake transport: nothing here reaches GitHub),
and a branch with no PR going through its personal review."""

import asyncio
import json
from dataclasses import dataclass

import httpx
import pytest
from conftest import git
from test_personal_review import Rig, commit, files_of

from toolbelt.ui.github_requests import GithubRequests
from toolbelt.ui.live_status import TrackedBranch
from toolbelt.ui.personal_review import ReviewRefused
from toolbelt.ui.review_comments import SentCommentStore, default_review_comments_path


@dataclass
class FakeRun:
    state: str = "running"
    summary: str | None = None
    error: str | None = None


class FakeChat:
    """The branch's agent session: remembers what it was sent, and a run ends
    when the test says so."""

    def __init__(self) -> None:
        self.sent: list[str] = []
        self.refuse: str | None = None
        #: Whether the branch has a session to continue (a send makes one).
        self.session = True
        #: While set and not open, a send waits.
        self.gate: asyncio.Event | None = None
        self.runs: dict[str, FakeRun] = {}
        self._ended: dict[str, asyncio.Event] = {}

    def has_session(self, repo_id: int, branch: str) -> bool:
        return self.session

    async def send(self, repo_id: int, branch: str, text: str) -> str:
        if self.gate is not None:
            await self.gate.wait()
        self.session = True
        if self.refuse is not None:
            raise ReviewRefused(self.refuse)
        self.sent.append(text)
        run_id = f"run{len(self.sent)}"
        self.runs[run_id] = FakeRun()
        self._ended[run_id] = asyncio.Event()
        return run_id

    async def finished(self, run_id: str) -> None:
        await self._ended[run_id].wait()

    def run_of(self, run_id: str) -> FakeRun | None:
        return self.runs.get(run_id)

    def end(self, r, run_id: str, run: FakeRun) -> None:
        """Ends the run the way ``run`` says."""
        self.runs[run_id] = run
        r.client.portal.call(self._ended[run_id].set)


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
def chat() -> FakeChat:
    return FakeChat()


@pytest.fixture
def rig(repo, git_remote, github, chat):
    async def token() -> str:
        return "t"

    r = Rig(
        repo,
        git_remote,
        GithubRequests(token=token, transport=httpx.MockTransport(github.handler)),
        branch_chat=chat,
    )
    from fastapi.testclient import TestClient

    with TestClient(r.app) as client:
        r.client = client  # type: ignore[attr-defined]
        r.events = r.app.state.hub.subscribe()  # type: ignore[attr-defined]
        r.wait_for(lambda: listed(r)["target"] == "personal", "the personal review")
        yield r


def revisions(r) -> dict:
    return {
        "repo": r.repo_id,
        "branch": "devon/a",
        "base": git("merge-base", "main", "devon/a", cwd=r.repo),
        "head": r.head,
    }


def listed(r) -> dict:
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


def state_of_comment(r, comment_id: int) -> dict:
    return next(c for c in listed(r)["comments"] if c["id"] == comment_id)


def wait_for_state(r, comment_id: int, state: str) -> dict:
    r.wait_for(
        lambda: state_of_comment(r, comment_id)["state"] == state,
        f"the comment to be {state}",
    )
    return state_of_comment(r, comment_id)


def open_the_pr(r) -> None:
    r.has_pr = True
    r.client.portal.call(
        lambda: r.app.state.refresher.snapshot(
            TrackedBranch(repo_id=r.repo_id, branch="devon/a", path=r.repo), max_age=0
        )
    )
    r.wait_for(
        lambda: r.client.get(
            "/api/review/threads", params={"repo": r.repo_id, "branch": "devon/a"}
        ).json()["threads"],
        "the PR",
    )


def test_a_comment_is_sent_to_the_agent_and_its_answer_shown(rig, chat):
    r = rig
    commit(r.repo, "a.txt", "one\ntwo\nthree\n", "Grow a")

    added = comment(r, start=2, end=3, body="  Why these?  ")

    assert added.status_code == 202
    assert added.json()["body"] == "Why these?"
    assert added.json()["state"] == "sending"
    wait_for_state(r, added.json()["id"], "working")
    [sent] = chat.sent
    assert "a.txt:2-3" in sent
    assert "```\ntwo\nthree\n```" in sent
    assert "Comment: Why these?" in sent
    assert "Change code only if the comment asks" in sent

    chat.end(r, "run1", FakeRun("succeeded", summary="They are the fixtures."))

    answered = wait_for_state(r, added.json()["id"], "answered")
    assert answered["reply"] == "They are the fixtures."
    assert answered["error"] is None
    r.client.delete(f"/api/review/comments/{added.json()['id']}")
    assert listed(r)["comments"] == []


def test_the_first_comment_on_a_branch_with_no_session_reads_starting_an_agent(
    rig, chat
):
    r = rig
    chat.session = False
    chat.gate = asyncio.Event()

    added = comment(r).json()

    wait_for_state(r, added["id"], "starting")
    r.client.portal.call(chat.gate.set)
    wait_for_state(r, added["id"], "working")
    assert chat.session
    second = comment(r, body="Second").json()
    assert state_of_comment(r, second["id"])["state"] in ("sending", "working")


def test_the_page_is_told_each_time_a_comment_moves_on(rig, chat):
    r = rig

    comment(r)
    r.wait_for(lambda: chat.sent, "the comment to be sent")
    chat.end(r, "run1", FakeRun("succeeded", summary="Because."))

    seen: list[str] = []

    def told() -> bool:
        while not r.events.empty():
            name, payload = r.events.get_nowait()
            if name == "review_comment":
                assert (payload["repo_id"], payload["head"]) == (r.repo_id, "devon/a")
                seen.append(name)
        return len(seen) >= 3

    r.wait_for(told, "events for sending, sent and answered")


def test_a_comment_the_agent_cannot_take_fails_and_can_be_sent_again(rig, chat):
    r = rig
    chat.refuse = "An agent is working on this now: stop it first."

    added = comment(r).json()

    failed = wait_for_state(r, added["id"], "failed")
    assert failed["error"] == chat.refuse
    assert chat.sent == []

    chat.refuse = None
    assert r.client.post(f"/api/review/comments/{added['id']}/send").status_code == 202
    wait_for_state(r, added["id"], "working")
    assert len(chat.sent) == 1
    # Only a comment that failed is sent again.
    assert r.client.post(f"/api/review/comments/{added['id']}/send").status_code == 409


def test_a_run_that_fails_fails_its_comment(rig, chat):
    r = rig
    added = comment(r).json()
    wait_for_state(r, added["id"], "working")

    chat.end(r, "run1", FakeRun("failed", error="The budget ran out."))

    assert wait_for_state(r, added["id"], "failed")["error"] == "The budget ran out."


def test_comments_go_to_the_agent_one_run_at_a_time(rig, chat):
    r = rig
    first = comment(r, body="First").json()
    second = comment(r, start=1, end=1, body="Second").json()
    wait_for_state(r, first["id"], "working")

    assert state_of_comment(r, second["id"])["state"] == "sending"
    assert len(chat.sent) == 1

    chat.end(r, "run1", FakeRun("succeeded", summary="One."))

    wait_for_state(r, second["id"], "working")
    assert "Comment: Second" in chat.sent[1]


def test_a_comment_left_sending_by_a_restart_reads_as_failed(rig):
    r = rig
    store = SentCommentStore(default_review_comments_path())
    stale = store.add(
        repo_id=r.repo_id,
        head="devon/a",
        path="a.txt",
        old_path=None,
        side="file",
        start_line=0,
        end_line=0,
        commit_id="",
        line_text="",
        body="Lost",
    )
    store.close()

    failed = state_of_comment(r, stale.id)

    assert failed["state"] == "failed"
    assert "restarted" in failed["error"]


def test_a_comment_needs_text_and_lines_the_file_has(rig):
    r = rig

    assert comment(r, body=" ").status_code == 409
    too_far = comment(r, start=1, end=9)
    assert too_far.status_code == 409
    assert "no lines 1-9" in too_far.json()["detail"]
    assert comment(r, path="a.txt", side="file", start=0, end=0).status_code == 202


def test_a_comment_is_outdated_when_its_lines_changed_and_not_when_they_did_not(rig):
    r = rig
    commit(r.repo, "a.txt", "one\ntwo\n", "Grow a")
    same = comment(r, start=1, end=1).json()
    changed = comment(r, start=2, end=2).json()
    assert [c["outdated"] for c in listed(r)["comments"]] == [False, False]

    commit(r.repo, "a.txt", "one\nTWO\n", "Edit line 2")

    by_id = {c["id"]: c["outdated"] for c in listed(r)["comments"]}
    assert by_id == {same["id"]: False, changed["id"]: True}

    commit(r.repo, "a.txt", "zero\none\nTWO\n", "Move the lines down")

    assert {c["id"]: c["outdated"] for c in listed(r)["comments"]}[same["id"]] is True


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
    assert listed(r)["comments"] == []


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
    assert "not awaiting its personal review" in other["reason"]


def test_a_review_is_never_posted_to_a_branchs_pr(rig, github):
    r = rig
    open_the_pr(r)
    comment(r, start=1, end=1, body="Why?")

    refused = submit(r, "request_changes", "Please look.")

    assert refused.status_code == 409
    assert "nothing is posted to GitHub" in refused.json()["detail"]
    assert github.reviews == []
    assert len(listed(r)["comments"]) == 1
