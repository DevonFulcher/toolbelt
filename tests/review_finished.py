"""A stand-in for ``review_viewed.ReviewProgressFeed`` that reports every
branch's diff as fully viewed, for tests of what happens once a review is
finished (a PR is opened or published)."""

import asyncio
from collections.abc import Sequence

from toolbelt.ui import api_models as api
from toolbelt.ui.review_viewed import ProgressRequest, ReviewProgressFeed


class ReviewFinished(ReviewProgressFeed):
    def __init__(self, gap: api.ReviewProgress | None = None) -> None:
        self.progress = gap or api.ReviewProgress(
            base="main",
            files=2,
            viewed_files=2,
            added=0,
            deleted=0,
            total_lines=10,
            remaining_lines=0,
        )

    def summaries(
        self, requests: Sequence[ProgressRequest]
    ) -> dict[tuple[int, str], api.ReviewProgress]:
        return {(r.repo_id, r.branch): self.progress for r in requests}

    def progress_now(self, request: ProgressRequest) -> api.ReviewProgress | None:
        return self.progress

    async def run(self) -> None:
        await asyncio.Event().wait()
