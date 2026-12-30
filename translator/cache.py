"""Bounded LRU cache with external-mutation freshness keys for worker --stdio (WM-05)."""
from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any


def file_stat_sig(path: str | Path) -> tuple[int, int]:
    """Cheap (mtime_ns, size) signature to detect external updates without rereading whole files."""
    p = Path(path)
    try:
        st = p.stat()
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (0, -1)


@dataclass(frozen=True)
class CacheKey:
    game: str
    project_id: str
    xml_sha256: str
    kind: str
    subkey: str
    glossary_sig: tuple[int, int] = (0, -1)
    sqlite_sig: tuple[int, int] = (0, -1)
    bdd_sig: tuple[int, int] = (0, -1)


class BoundedLruCache:
    """Thread-safe-friendly bounded LRU cache tracking hits, misses, and evictions."""

    def __init__(self, max_entries: int = 256) -> None:
        self.max_entries = max(1, int(max_entries))
        self._data: OrderedDict[Any, Any] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    def get(self, key: Any, default: Any = None) -> Any:
        if key in self._data:
            self._data.move_to_end(key)
            self.hits += 1
            return self._data[key]
        self.misses += 1
        return default

    def set(self, key: Any, value: Any) -> None:
        if key in self._data:
            self._data.move_to_end(key)
            self._data[key] = value
            return
        self._data[key] = value
        while len(self._data) > self.max_entries:
            self._data.popitem(last=False)
            self.evictions += 1

    def invalidate_project(self, project_id: str) -> int:
        to_drop = [k for k in self._data if isinstance(k, CacheKey) and k.project_id == project_id]
        for k in to_drop:
            del self._data[k]
        return len(to_drop)

    def clear(self) -> None:
        self._data.clear()

    def stats(self) -> dict[str, int]:
        return {
            "entries": len(self._data),
            "max_entries": self.max_entries,
            "hits": self.hits,
            "misses": self.misses,
            "evictions": self.evictions,
        }
