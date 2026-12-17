"""Keeps the whole catalogue lists (contract 10.21).

The API allows 2 calls a minute per list, so every filter and search is done on one kept
copy. Memory only, one per client. This module holds the rules; the sync and async clients
bring their own lock and perform the load.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from ._flows import _uncertain
from .errors import Shop2TopupError

__all__ = ["KeptList", "ListSlot", "CatalogCache"]

# An old list is still served this long when loading a new one fails.
OLD_LIST_SECONDS = 3600.0
# While an old list is served, how long until the next try to load a new one.
TRY_AGAIN_SECONDS = 60.0


class KeptList:
    """One whole list as the API sent it. Never changed after it is stored."""

    __slots__ = ("rows", "locked")

    def __init__(self, rows: List[Dict[str, Any]], locked: bool) -> None:
        self.rows = rows
        self.locked = locked


class ListSlot:
    """The kept copy of one list and what happened to its last load."""

    def __init__(self, keep: float) -> None:
        self._keep = keep
        self._list: Optional[KeptList] = None
        self._at = 0.0
        self._next_try = 0.0
        self._error: Optional[Shop2TopupError] = None
        self.failures = 0

    def look(self, now: float) -> Tuple[Optional[KeptList], Optional[KeptList]]:
        """``(serve, old)``: the list to serve now (None = load it), the old one to fall back on."""
        kept, age = self._list, now - self._at
        if kept is None or age < 0:
            return None, None
        if age < self._keep:
            return kept, None
        if age >= OLD_LIST_SECONDS:
            return None, None
        if now < self._next_try:
            return kept, None
        return None, kept

    def raise_if_failed_since(self, seen: int) -> None:
        """The load this call waited for failed: same answer, no second request."""
        if self.failures != seen and self._error is not None:
            raise self._error.with_traceback(None)

    def loaded(self, now: float, kept: KeptList) -> KeptList:
        self._list, self._at, self._next_try, self._error = kept, now, 0.0, None
        return kept

    def failed(self, now: float, old: Optional[KeptList], err: Shop2TopupError) -> KeptList:
        """The old list when the API is busy, down or unreachable; otherwise raises ``err``
        (a refusal of the key or the account is not hidden)."""
        if old is not None and (err.status == 429 or _uncertain(err)):
            self._next_try = now + TRY_AGAIN_SECONDS
            return old
        self._list = None
        self._error = err
        self.failures += 1
        raise err


class CatalogCache:
    def __init__(self, keep: float) -> None:
        self._keep = keep
        self._slots: Dict[Tuple[str, Optional[str]], ListSlot] = {}

    def slot(self, key: Tuple[str, Optional[str]]) -> ListSlot:
        return self._slots.setdefault(key, ListSlot(self._keep))
