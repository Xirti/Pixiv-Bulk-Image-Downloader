"""Search snapshots, their retained page windows and commit checks."""
from __future__ import annotations

import secrets
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from moku.pixiv_adapter import PixivPolicyError, copy_search_item
from moku.gallery.requests import SearchCancelledError
from moku.gallery.search import SearchResultIndex, SearchPageCache, build_result_page_rows, result_window_trim_count

SEARCH_PER_PAGE = 36
SEARCH_PREFETCH_AHEAD = 3
SEARCH_KEEP_BEHIND = 6
MAX_SEARCH_SESSIONS = 12
SEARCH_SESSION_IDLE_SECONDS = 30 * 60.0
MAX_HISTORY_SOURCES = 32


class AuthorizationRevokedError(PixivPolicyError):
    pass


class SearchSessions:
    def __init__(self, guard, *, check_authorization, check_cancelled, authorize_images, prune_images):
        self.guard = guard
        self.check_authorization = check_authorization
        self.check_cancelled = check_cancelled
        self.authorize_images = authorize_images
        self.prune_images = prune_images
        self.entries = OrderedDict()
        self.pages = SearchPageCache(keep_behind=SEARCH_KEEP_BEHIND, max_sessions=MAX_SEARCH_SESSIONS)
        self.history = {}
        self._locks = weakref.WeakValueDictionary()
        self._history_locks = weakref.WeakValueDictionary()
        self._history_guard = threading.Lock()

    @contextmanager
    def read(self, key, epoch, cancel, *, check_source=None):
        # Hold only the per-key lock over upstream reads. The shared guard
        # serializes short local commits with logout and cache invalidation.
        with self.guard:
            lock = self._locks.setdefault(key, threading.Lock())
        while not lock.acquire(timeout=0.1):
            self.check_cancelled(cancel)
        try:
            self.check_cancelled(cancel)
            with self.guard:
                self.check_authorization(epoch)
                self.check_cancelled(cancel)
                if check_source:
                    check_source()
                session = self._touch(key)
            yield SearchRead(self, key, session, epoch, cancel, check_source)
        finally:
            lock.release()

    def _touch(self, key):
        now = time.monotonic()
        active = set(self._locks)
        for other, row in list(self.entries.items()):
            if other not in active and now - row["touched"] >= SEARCH_SESSION_IDLE_SECONDS:
                self.drop(other)
        session = self.entries.pop(key, None)
        if session is None:
            session = {
                "items": [], "baseIndex": 0, "sourceOffsets": {},
                "sourceDone": {}, "sourceBounds": {}, "sourceAnchors": {},
                "truncatedDates": set(),
                "identity": secrets.token_hex(16), "identityIndex": SearchResultIndex(),
            }
        session["touched"] = now
        self.entries[key] = session
        while len(self.entries) > MAX_SEARCH_SESSIONS:
            stale = next((k for k in self.entries if k not in active), None)
            if stale is None:
                break
            self.drop(stale)
        return session

    def drop(self, key):
        with self.guard:
            self.prune_images(key)
            session = self.entries.pop(key, None)
            if session is not None:
                session["identityIndex"].close()
            self.pages.drop(key)
            for source in list(self.history):
                if len(source) == 4 and source[1] == key:
                    del self.history[source]

    def revoke(self):
        with self.guard:
            for key in list(self.history):
                if key[1] == "r18":
                    del self.history[key]
            for key in list(self.entries):
                self.drop(key)

    def clear(self):
        # The caller already revoked all search image tokens in one pass.
        with self.guard:
            self.history.clear()
            self.pages.clear()
            for session in self.entries.values():
                session["identityIndex"].close()
            self.entries.clear()

    @contextmanager
    def source(self, tag, mode, namespace, date_range):
        key = (tag, mode) if namespace is None else ("search", namespace, tag, mode)
        with self._history_guard:
            lock = self._history_locks.setdefault(key, threading.Lock())
        with lock:
            with self.guard:
                # A reset may win between the cursor read and acquiring the source lock.
                if namespace and namespace[0] == "tags" and namespace not in self.entries:
                    raise SearchCancelledError("搜索缓存已重置")
                state = self._history_state(key, tag, mode, namespace, date_range)
            yield state

    def _history_state(self, key, tag, mode, namespace, date_range):
        state = self.history.get(key)
        session = self.entries.get(namespace)
        if state is None and session is not None:
            state = session.get("sourceCheckpoints", {}).pop((tag, mode), None)
        if state is None:
            state = {
                "items": [], "ids": set(), "queue": [],
                "nextEnd": date_range.end if date_range else datetime.now(timezone(timedelta(hours=9))).date(),
                "minDate": max(date(2007, 9, 10), date_range.start) if date_range else date(2007, 9, 10),
                "baseOffset": 0, "exhausted": False, "truncatedDates": [],
            }
        self.history[key] = state
        state["touched"] = time.monotonic()
        excess = len(self.history) - MAX_HISTORY_SOURCES
        if excess > 0:
            with self._history_guard:
                active = set(self._history_locks)
            candidates = sorted(
                (k for k in self.history if k != key and k not in active
                 and (len(k) != 4 or k[1] not in self._locks)),
                key=lambda k: (self.history[k]["touched"], repr(k)),
            )
            for stale_key in candidates[:excess]:
                stale = self.history.pop(stale_key)
                if len(stale_key) == 4:
                    _, owner_key, source_tag, source_mode = stale_key
                    owner = self.entries.get(owner_key)
                    if owner is not None:
                        source = source_tag, source_mode
                        _trim_history_rows(stale, owner["sourceOffsets"].get(source, 0))
                        owner.setdefault("sourceCheckpoints", {})[source] = stale
        return state

    def source_offset(self, key, tag, mode):
        with self.guard:
            session = self.entries.get(key)
            return session["sourceOffsets"].get((tag, mode), 0) if session else 0

    def trim_source(self, key, tag, mode):
        with self.guard:
            state = self.history.get(("search", key, tag, mode))
            if state is not None:
                offset = self.entries[key]["sourceOffsets"][tag, mode]
                _trim_history_rows(state, offset - SEARCH_KEEP_BEHIND * SEARCH_PER_PAGE)


@dataclass
class SearchRead:
    store: SearchSessions
    key: tuple
    session: dict
    epoch: int | None
    cancel: threading.Event | None
    check_source: Callable | None = None

    @contextmanager
    def commit(self):
        with self.store.guard:
            self.store.check_authorization(self.epoch)
            self.store.check_cancelled(self.cancel)
            if self.check_source:
                self.check_source()
            if self.store.entries.get(self.key) is not self.session:
                raise SearchCancelledError("搜索缓存已重置")
            yield

    def window(self, page, desired):
        # read() already checked the owner under the per-key lock. Only
        # restoring evicted rows needs a second guarded write.
        session = self.session
        index = session["identityIndex"]
        base = session["baseIndex"]
        if (page - 1) * SEARCH_PER_PAGE < base or min(desired, index.emitted_count) > base + len(session["items"]):
            with self.commit():
                start = min(index.emitted_count, (max(1, page - SEARCH_KEEP_BEHIND) - 1) * SEARCH_PER_PAGE)
                end = min(index.emitted_count, (page + SEARCH_PREFETCH_AHEAD) * SEARCH_PER_PAGE)
                session["items"] = index.read_results(start, end)
                session["baseIndex"] = start
        return session

    def publish(self, page, loaded, include_tail, *, prefetch, authorize_images=True, account_bound=False):
        session = self.session
        complete = loaded // SEARCH_PER_PAGE
        if loaded > (page - 1) * SEARCH_PER_PAGE:
            complete = max(complete, page)
        if include_tail and loaded:
            complete = max(complete, (loaded + SEARCH_PER_PAGE - 1) // SEARCH_PER_PAGE)
        rows = build_result_page_rows(
            session["items"], base_index=session["baseIndex"], current_page=page,
            complete_through=complete, per_page=SEARCH_PER_PAGE, ahead=SEARCH_PREFETCH_AHEAD,
        )
        with self.commit():
            cache = self.store.pages
            cache.store_pages(self.key, page, rows)
            selected = cache.get_page(self.key, page) or []
            available = cache.available_pages(self.key)
            remove = result_window_trim_count(
                len(session["items"]), base_index=session["baseIndex"], current_page=page,
                per_page=SEARCH_PER_PAGE, keep_behind=SEARCH_KEEP_BEHIND,
            )
            if remove:
                del session["items"][:remove]
                session["baseIndex"] += remove
            items = [] if prefetch else [copy_search_item(item) for item in selected]
            if authorize_images and items:
                self.store.authorize_images(items, search_session=self.key, search_page=page,
                                            authorization_epoch=self.epoch, account_bound=account_bound)
        if self.epoch is not None:
            try:
                self.store.check_authorization(self.epoch)
            except AuthorizationRevokedError:
                self.store.drop(self.key)
                raise
        return items, available, available[-1] if available else 0


def _trim_history_rows(state: dict, keep_from: int) -> None:
    base = int(state.get("baseOffset", 0))
    remove_count = min(len(state["items"]), keep_from - base)
    if remove_count <= 0:
        return
    removed = state["items"][:remove_count]
    del state["items"][:remove_count]
    state["baseOffset"] = base + remove_count
    retained_ids = {str(row.get("id") or "") for row in state["items"]}
    for row in removed:
        artwork_id = str(row.get("id") or "")
        if artwork_id and artwork_id not in retained_ids:
            state["ids"].discard(artwork_id)
