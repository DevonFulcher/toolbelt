"""The diff review's routes: the files changed between two revisions of a
tracked repo, a file's structural diff, and a language server's answers about
its code."""

import asyncio
import logging
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response

from toolbelt.diff_review.difftastic import structural_diff
from toolbelt.diff_review.file_cache import FileCache, FileKey
from toolbelt.diff_review.lsp import LspError, LspSessions
from toolbelt.diff_review.revisions import (
    RevisionError,
    RevisionPair,
    Side,
    has_origin_branch,
    has_since_ref,
)
from toolbelt.git.stack.store import StackStore, default_db_path
from toolbelt.ui import api_models as api

ChangeStatus = Literal["A", "M", "D", "R"]
SideName = Literal["old", "new"]

_log = logging.getLogger(__name__)

_COMMIT_ID = re.compile(r"[0-9a-f]{40}")

#: What a client gets when it left before its file's diff was started.
_CLIENT_CLOSED_REQUEST = 499


def revision_pair(
    repo_id: int,
    base: str,
    head: str,
    *,
    fetch_base: Callable[[Path, str], None] | None = None,
) -> RevisionPair:
    """The pair for the names a client gave. A ``base`` that is not a tracked
    branch is a trunk: it is read as ``origin/<base>`` (the local ``main`` is
    often stale), after ``fetch_base(repo, base)`` has refreshed it when that
    is given."""
    store = StackStore(default_db_path())
    try:
        paths = {repo.id: repo.path for repo in store.repos()}
        tracked = set(store.all_parents(repo_id)) if repo_id in paths else set()
    finally:
        store.close()
    if repo_id not in paths:
        raise HTTPException(status_code=404, detail=f"no repo {repo_id}")
    # Commit ids name their commits exactly (the files list hands them out), so
    # they need no lookup.
    if _COMMIT_ID.fullmatch(base) and _COMMIT_ID.fullmatch(head):
        return RevisionPair(
            paths[repo_id],
            base,
            head,
            exact_base=has_since_ref(paths[repo_id], base),
        )
    trunk = base not in tracked
    if trunk and fetch_base is not None:
        name = base.removeprefix("origin/")
        # Only a branch git already follows on origin: a tag or a commit
        # abbreviation is not something to fetch.
        if has_origin_branch(paths[repo_id], name):
            fetch_base(paths[repo_id], name)
    try:
        return RevisionPair.resolve(
            paths[repo_id], base=base, head=head, base_is_trunk=trunk
        )
    except RevisionError as err:
        raise HTTPException(status_code=400, detail=str(err)) from err


def _build_file(
    pair: RevisionPair,
    old_commit: str,
    new_commit: str,
    status: ChangeStatus,
    path: str,
    old_path: str | None,
    sessions: LspSessions,
) -> bytes:
    """The serialized ``ReviewFile`` of ``path`` between the two commits."""
    git_started = time.perf_counter()
    old_text = "" if status == "A" else pair.text_at(old_commit, old_path or path)
    new_text = "" if status == "D" else pair.text_at(new_commit, path)
    difft_started = time.perf_counter()
    diff = structural_diff(path, old_text=old_text, new_text=new_text)
    serialize_started = time.perf_counter()
    server = sessions.server_for(path)
    body = (
        api.ReviewFile(
            path=path,
            old_path=old_path,
            status=status,
            old_text=old_text,
            new_text=new_text,
            difftastic=diff,
            language_server=server.language if server is not None else None,
        )
        .model_dump_json()
        .encode()
    )
    _log.info(
        "review file %s: git %.0f ms, difftastic %.0f ms, serialize %.0f ms",
        path,
        (difft_started - git_started) * 1000,
        (serialize_started - difft_started) * 1000,
        (time.perf_counter() - serialize_started) * 1000,
    )
    return body


def review_router(
    sessions: LspSessions,
    *,
    fetch_base: Callable[[Path, str], None] | None = None,
) -> APIRouter:
    """``fetch_base(repo, base)`` refreshes ``origin/<base>`` before the files
    list resolves a trunk base (see ``revision_pair``)."""
    router = APIRouter(prefix="/api/review")
    cache = FileCache()

    @router.get("/files", response_model=api.ReviewFiles)
    def files(repo: int, base: str, head: str) -> api.ReviewFiles:
        started = time.perf_counter()
        try:
            pair = revision_pair(repo, base, head, fetch_base=fetch_base)
            old_commit, new_commit = pair.commits()
            changed = pair.changed_files()
        except RevisionError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        _log.info(
            "review files: %d files in %.0f ms",
            len(changed),
            (time.perf_counter() - started) * 1000,
        )
        return api.ReviewFiles(
            old_commit=old_commit, new_commit=new_commit, files=changed
        )

    @router.post("/since-viewed", response_model=api.ReviewSinceViewedList)
    def since_viewed(body: api.ReviewSinceViewedRequest) -> api.ReviewSinceViewedList:
        """What changed in each viewed file since the commit it was viewed at.
        The diff itself comes from ``/file`` with that commit as ``base``."""
        paths_by_commit: dict[str, list[str]] = {}
        for viewed in body.viewed:
            if not _COMMIT_ID.fullmatch(viewed.commit):
                raise HTTPException(
                    status_code=400, detail=f"not a commit id: {viewed.commit!r}"
                )
            paths_by_commit.setdefault(viewed.commit, []).append(viewed.path)
        found: list[api.ReviewSinceViewed] = []
        try:
            for commit, paths in paths_by_commit.items():
                pair = revision_pair(body.repo, commit, body.head)
                trunk = revision_pair(body.repo, body.base, body.head).base
                found.extend(pair.since_viewed(paths, trunk))
        except RevisionError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err
        return api.ReviewSinceViewedList(files=found)

    @router.get("/file", response_model=api.ReviewFile)
    async def file(
        request: Request,
        repo: int,
        base: str,
        head: str,
        status: ChangeStatus,
        path: str,
        old_path: str | None = None,
    ) -> Response:
        """A file's texts and structural diff, as JSON. Diffs are kept by
        commit (see ``FileCache``); difftastic runs at most a few at a time,
        and a request whose client has gone before its turn is dropped."""
        started = time.perf_counter()
        pair = await asyncio.to_thread(revision_pair, repo, base, head)
        if _COMMIT_ID.fullmatch(base) and _COMMIT_ID.fullmatch(head):
            old_commit, new_commit = base, head
        else:
            try:
                old_commit, new_commit = await asyncio.to_thread(pair.commits)
            except RevisionError as err:
                raise HTTPException(status_code=400, detail=str(err)) from err
        key = FileKey(repo, old_commit, new_commit, status, path, old_path)
        cached = cache.get(key)
        if cached is not None:
            _log.info(
                "review file %s: cached, %.0f ms",
                path,
                (time.perf_counter() - started) * 1000,
            )
            return Response(content=cached, media_type="application/json")
        try:
            async with cache.lock(key):
                cached = cache.get(key)
                if cached is None:
                    waiting = time.perf_counter()
                    async with cache.slots:
                        if await request.is_disconnected():
                            return Response(status_code=_CLIENT_CLOSED_REQUEST)
                        queued_ms = (time.perf_counter() - waiting) * 1000
                        try:
                            cached = await asyncio.to_thread(
                                _build_file,
                                pair,
                                old_commit,
                                new_commit,
                                status,
                                path,
                                old_path,
                                sessions,
                            )
                        except RevisionError as err:
                            raise HTTPException(
                                status_code=400, detail=str(err)
                            ) from err
                    cache.put(key, cached)
                    _log.info(
                        "review file %s: built, %.0f ms (%.0f ms queued), %d bytes",
                        path,
                        (time.perf_counter() - started) * 1000,
                        queued_ms,
                        len(cached),
                    )
        finally:
            cache.release(key)
        return Response(content=cached, media_type="application/json")

    @router.get("/text", response_model=str)
    def text(repo: int, base: str, head: str, side: SideName, path: str) -> str:
        try:
            return revision_pair(repo, base, head).text(Side(side), path)
        except RevisionError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

    @router.get("/hover", response_model=api.ReviewHover)
    def hover(
        repo: int,
        base: str,
        head: str,
        side: SideName,
        path: str,
        line: int,
        character: int,
    ) -> api.ReviewHover:
        pair = revision_pair(repo, base, head)
        try:
            return sessions.session(pair, Side(side), path).hover(path, line, character)
        except (RevisionError, LspError) as err:
            raise HTTPException(status_code=502, detail=str(err)) from err

    @router.get("/definition", response_model=api.ReviewDefinition)
    def definition(
        repo: int,
        base: str,
        head: str,
        side: SideName,
        path: str,
        line: int,
        character: int,
    ) -> api.ReviewDefinition:
        pair = revision_pair(repo, base, head)
        try:
            return sessions.session(pair, Side(side), path).definition(
                path, line, character
            )
        except (RevisionError, LspError) as err:
            raise HTTPException(status_code=502, detail=str(err)) from err

    return router
