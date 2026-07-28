from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator


@dataclass
class _Entry:
    lock: asyncio.Lock
    users: int = 0


class AsyncKeyedLock:
    """Serialize work per key and remove idle keys without races."""

    def __init__(self):
        self._guard = asyncio.Lock()
        self._entries: dict[str, _Entry] = {}

    @asynccontextmanager
    async def hold(self, key: str) -> AsyncIterator[None]:
        clean_key = str(key or "")
        async with self._guard:
            entry = self._entries.get(clean_key)
            if entry is None:
                entry = _Entry(lock=asyncio.Lock())
                self._entries[clean_key] = entry
            entry.users += 1
        try:
            async with entry.lock:
                yield
        finally:
            async with self._guard:
                entry.users = max(0, entry.users - 1)
                if entry.users == 0 and self._entries.get(clean_key) is entry:
                    self._entries.pop(clean_key, None)

    def __len__(self) -> int:
        return len(self._entries)
