# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
"""Process-wide ownership of cancellable reads and their early control signals."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
import re
import threading
import time
from types import MappingProxyType

from moku.network.coordinator import TrackedReadEvent
from moku.gallery.search import SearchInputError


MAX_TRACKED_SEARCH_REQUESTS = 64
SEARCH_CANCEL_TOMBSTONE_SECONDS = 120.0
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{16,128}")
_lock = threading.Lock()
_active: dict[str, TrackedReadEvent] = {}
_cancelled: OrderedDict[str, float] = OrderedDict()
_promotions: OrderedDict[str, float] = OrderedDict()

# Existing diagnostics can observe registrations without mutating the registry.
SEARCH_REQUESTS = MappingProxyType(_active)
SEARCH_CANCELLED = MappingProxyType(_cancelled)
PENDING_READ_PROMOTIONS = MappingProxyType(_promotions)


class SearchCancelledError(RuntimeError):
    pass


class SearchRequestConflictError(RuntimeError):
    pass


class SearchRequestLimitError(RuntimeError):
    pass


def _identity(value: object) -> str:
    return str(value or "").strip()


def parse_search_request_id(value: object, *, required: bool = False) -> str:
    request_id = _identity(value)
    if (request_id or required) and not _IDENTIFIER.fullmatch(request_id):
        raise SearchInputError("搜索请求标识无效")
    return request_id


def parse_search_snapshot_id(value: object) -> str:
    snapshot_id = _identity(value)
    if snapshot_id and not _IDENTIFIER.fullmatch(snapshot_id):
        raise SearchInputError("搜索快照标识无效")
    return snapshot_id


def _expire_signals() -> float:
    """All signal writes and expiry checks run under the registration lock."""
    now = time.monotonic()
    for signals in (_cancelled, _promotions):
        while signals and next(iter(signals.values())) <= now:
            signals.popitem(last=False)
    return now


def _record_cancellation(identity: str, now: float) -> None:
    _cancelled[identity] = now + SEARCH_CANCEL_TOMBSTONE_SECONDS
    _cancelled.move_to_end(identity)


def register_search_request(request_id: str) -> TrackedReadEvent:
    identity = parse_search_request_id(request_id, required=True)
    with _lock:
        _expire_signals()
        if identity in _cancelled:
            raise SearchCancelledError("搜索已取消")
        if identity in _active:
            raise SearchRequestConflictError("搜索请求标识正在使用")
        if len(_active) >= MAX_TRACKED_SEARCH_REQUESTS:
            raise SearchRequestLimitError("同时进行的搜索过多，请先停止正在运行的搜索")
        event = TrackedReadEvent()
        if _promotions.pop(identity, None) is not None:
            event.priority.promote()
        _active[identity] = event
        return event


def release_search_request(request_id: str, event: threading.Event) -> None:
    identity = _identity(request_id)
    with _lock:
        # A reset can retire this event while its caller is still unwinding.
        if _active.get(identity) is event:
            _active.pop(identity, None)


@contextmanager
def track_search_request(request_id: str, check: Callable[[threading.Event | None], None]):
    event = register_search_request(request_id) if request_id else None
    try:
        # The server's shutdown and browsing checks run outside the registry lock.
        check(event)
        yield event
    finally:
        if event is not None:
            release_search_request(request_id, event)


def cancel_search_request(request_id: object) -> bool:
    identity = parse_search_request_id(request_id, required=True)
    with _lock:
        now = _expire_signals()
        _promotions.pop(identity, None)
        _record_cancellation(identity, now)
        event = _active.get(identity)
        if event is not None:
            event.set()
        return event is not None


def promote_read_request(request_id: object) -> None:
    identity = parse_search_request_id(request_id, required=True)
    with _lock:
        now = _expire_signals()
        if identity in _cancelled:
            return
        event = _active.get(identity)
        if event is not None:
            if not event.is_set():
                event.priority.promote()
            return
        # The control POST can arrive before the read it promotes.
        _promotions[identity] = now + SEARCH_CANCEL_TOMBSTONE_SECONDS
        _promotions.move_to_end(identity)
        if len(_promotions) > MAX_TRACKED_SEARCH_REQUESTS:
            _promotions.popitem(last=False)


def cancel_all_search_requests() -> None:
    with _lock:
        now = _expire_signals()
        for identity, event in _active.items():
            event.set()
            _record_cancellation(identity, now)
        _active.clear()
        _promotions.clear()


@contextmanager
def search_request_publication():
    """Serialize the last cancellation check and login commit. Credentials lock first."""
    with _lock:
        yield
