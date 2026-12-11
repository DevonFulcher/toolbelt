"""Diffs of one file between two commits, kept so that opening the review
again (or scrolling back to a file) costs nothing: a diff between two commits
never changes, so it is keyed by the commits and never invalidated."""

import asyncio
import os
from collections import OrderedDict
from dataclasses import dataclass

#: difftastic is CPU bound: more at once than this only slows each of them.
DIFFTASTIC_SLOTS = min(4, os.cpu_count() or 1)

#: The cached diffs' serialized size in total; the least recently used go first.
MAX_CACHED_BYTES = 256 * 1024 * 1024


@dataclass(frozen=True)
class FileKey:
    repo: int
    old_commit: str
    new_commit: str
    status: str
    path: str
    old_path: str | None


class FileCache:
    """Serialized ``ReviewFile`` responses by ``FileKey``, with the bounded
    number of difftastic runs and the per-file lock that one build needs: two
    requests for the same file build it once."""

    def __init__(
        self, *, slots: int = DIFFTASTIC_SLOTS, max_bytes: int = MAX_CACHED_BYTES
    ) -> None:
        self._max_bytes = max_bytes
        self._entries: OrderedDict[FileKey, bytes] = OrderedDict()
        self._size = 0
        self._locks: dict[FileKey, asyncio.Lock] = {}
        self.slots = asyncio.Semaphore(slots)

    def get(self, key: FileKey) -> bytes | None:
        body = self._entries.get(key)
        if body is not None:
            self._entries.move_to_end(key)
        return body

    def put(self, key: FileKey, body: bytes) -> None:
        if key in self._entries:
            self._size -= len(self._entries[key])
        self._entries[key] = body
        self._size += len(body)
        while self._size > self._max_bytes and len(self._entries) > 1:
            _, evicted = self._entries.popitem(last=False)
            self._size -= len(evicted)

    def lock(self, key: FileKey) -> asyncio.Lock:
        return self._locks.setdefault(key, asyncio.Lock())

    def release(self, key: FileKey) -> None:
        self._locks.pop(key, None)
