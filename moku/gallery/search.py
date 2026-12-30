from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import unicodedata
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Hashable, Iterable

from moku.pixiv_adapter import ArtworkRatingError, matches_content_mode
from moku.pixiv_read_trace import TRACE_PID, trace_artwork_rows
from moku.gallery.aliases import aliases_for, normalize_alias_key


_encode_row = json.JSONEncoder(ensure_ascii=False, separators=(",", ":")).encode


class SearchInputError(ValueError):
    pass


class SearchResultIndex:
    """Snapshot-owned identities and an ordered pending queue in temporary SQLite storage.

    Normalized rows and their committed positions remain indexed so revisiting
    an evicted display page cannot turn into a new remote search. These rows
    never contain image capabilities or account credentials.
    Its owner must close it when the snapshot is dropped or evicted.
    """

    def __init__(self) -> None:
        self._connection = None
        self._pending = 0
        self._emitted = 0
        self._last_output = None

    def _open(self):
        if self._connection is None:
            # An empty filename gives SQLite a private temporary database.
            # It can spill to disk and is removed when the connection closes.
            self._connection = sqlite3.connect("", check_same_thread=False)
            try:
                self._connection.execute("PRAGMA journal_mode=MEMORY")
                self._connection.execute("PRAGMA synchronous=OFF")
                self._connection.execute("""CREATE TABLE identities (
                    id TEXT PRIMARY KEY, date TEXT NOT NULL,
                    sort_length INTEGER NOT NULL, sort_id TEXT NOT NULL,
                    payload TEXT NOT NULL, position INTEGER
                )""")
                self._connection.execute("""CREATE INDEX pending_order ON identities
                    (date DESC, sort_length DESC, sort_id DESC) WHERE position IS NULL""")
                self._connection.execute("CREATE UNIQUE INDEX output_order ON identities(position) WHERE position IS NOT NULL")
            except Exception:
                self.close()
                raise
        return self._connection

    @property
    def pending_count(self) -> int:
        return self._pending

    @property
    def emitted_count(self) -> int:
        return self._emitted

    def add(self, items: Iterable[dict]) -> None:
        if not items:
            return

        def records():
            for item in items:
                artwork_id = str(item["id"])
                number = int(artwork_id)
                stamp = str(item.get("sortDate") or item.get("date") or "")
                # Later uploads cannot move ahead of the committed prefix.
                if self._last_output is not None and (stamp, number) > self._last_output:
                    continue
                sort_id = str(number)
                payload = _encode_row(item)
                yield artwork_id, stamp, len(sort_id), sort_id, payload

        with self._open() as db:
            inserted = db.executemany("INSERT OR IGNORE INTO identities VALUES (?, ?, ?, ?, ?, NULL)", records())
        self._pending += inserted.rowcount

    def advance_ready(self, upper_bound: tuple[str, int | None] | None, limit: int) -> int:
        """Commit ordered positions without decoding works outside the requested page."""
        if not self._pending or limit <= 0:
            return 0
        condition, args = "", []
        if upper_bound is not None:
            day, number = upper_bound
            if number is None:
                condition = " AND date > ?"
                args = [day]
            else:
                number_text = str(number)
                condition = """ AND (date > ? OR (date = ? AND
                    (sort_length > ? OR (sort_length = ? AND sort_id >= ?))))"""
                args = [day, day, len(number_text), len(number_text), number_text]
        rows = self._connection.execute(
            "SELECT rowid,date,sort_id FROM identities WHERE position IS NULL" + condition
            + " ORDER BY date DESC,sort_length DESC,sort_id DESC LIMIT ?",
            [*args, int(limit)],
        ).fetchall()
        if not rows:
            return 0
        with self._connection:
            self._connection.executemany(
                "UPDATE identities SET position=? WHERE rowid=?",
                ((self._emitted + index, row[0]) for index, row in enumerate(rows)),
            )
        self._pending -= len(rows)
        self._emitted += len(rows)
        _, stamp, number = rows[-1]
        self._last_output = stamp, int(number)
        return len(rows)

    def take_ready(self, upper_bound: tuple[str, int | None] | None, limit: int) -> list[dict]:
        start = self._emitted
        self.advance_ready(upper_bound, limit)
        return self.read_results(start, self._emitted)

    def read_results(self, start: int, end: int) -> list[dict]:
        if self._connection is None or end <= start:
            return []
        rows = self._connection.execute(
            "SELECT payload FROM identities WHERE position >= ? AND position < ? ORDER BY position",
            (max(0, start), min(end, self._emitted)),
        )
        return [json.loads(payload) for (payload,) in rows]

    def append_results(self, items: Iterable[dict]) -> list[dict]:
        """Commit author-search batches in their existing order, without a watermark."""
        connection = self._open()
        values = []
        with connection:
            for item in items:
                artwork_id = str(item["id"])
                sort_id = str(int(artwork_id))
                inserted = connection.execute(
                    "INSERT OR IGNORE INTO identities VALUES (?, ?, ?, ?, ?, ?)",
                    (artwork_id, str(item.get("sortDate") or item.get("date") or ""),
                     len(sort_id), sort_id,
                     _encode_row(item),
                     self._emitted + len(values)),
                )
                if inserted.rowcount:
                    values.append(item)
        self._emitted += len(values)
        return values

    def close(self) -> None:
        if self._connection is not None:
            try:
                self._connection.close()
            except sqlite3.Error:
                logging.getLogger("moku.search").warning("Temporary search index close failed")
            self._connection = None


@dataclass(frozen=True)
class SearchDateRange:
    start: date
    end: date

    def contains(self, publication_date: str) -> bool:
        # Normalized artwork dates use Pixiv's Japan-time calendar day.
        return self.start.isoformat() <= publication_date <= self.end.isoformat()


def parse_search_date_range(start: str = "", end: str = "") -> SearchDateRange | None:
    if not start and not end:
        return None
    if not start or not end:
        raise SearchInputError("请同时填写开始和结束日期")
    try:
        if not all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) for value in (start, end)):
            raise ValueError
        bounds = SearchDateRange(date.fromisoformat(start), date.fromisoformat(end))
    except ValueError:
        raise SearchInputError("发布时间必须是有效的 YYYY-MM-DD 日期") from None
    if bounds.start > bounds.end:
        raise SearchInputError("开始日期不能晚于结束日期")
    return bounds


@dataclass(frozen=True)
class SearchQuery:
    kind: str
    value: str
    # Echo the original input without making spelling part of snapshot identity.
    original: str = field(compare=False, repr=False, default="")


def parse_search_query(value: str | SearchQuery, *, max_length: int = 60) -> SearchQuery:
    if isinstance(value, SearchQuery):
        return value
    text = str(value or "").strip()
    match = re.fullmatch(r"(?is)(pid|uid|author)\s*[:：]\s*(.*)", text)
    if not match:
        return SearchQuery("tags", text or "原创", value)
    kind = match.group(1).casefold()
    raw_target = match.group(2).strip()
    if kind == "author" and len(raw_target) > max_length:
        raise SearchInputError(f"作者名称最多 {max_length} 个字符，可改用 UID 搜索")
    target = raw_target[:max_length]
    if not target:
        raise SearchInputError(f"{kind} 搜索缺少目标")
    if kind in {"pid", "uid"} and (
        len(raw_target) > max_length or not target.isascii() or not target.isdigit()
    ):
        label = "作品 ID" if kind == "pid" else "用户 ID"
        raise SearchInputError(f"{kind} 必须是 Pixiv 的纯数字{label}")
    return SearchQuery(kind, target, value)


def parse_search_tags(value: str, *, max_tags: int = 6, max_length: int = 60) -> tuple[str, ...]:
    """Split semicolon-separated tags; whitespace inside a tag is significant."""
    tags: dict[str, str] = {}
    for raw in re.split(r"[;；]", str(value or "")):
        tag = unicodedata.normalize("NFKC", raw).strip()
        if len(tag) > max_length:
            raise SearchInputError(f"每个标签最多 {max_length} 个字符")
        folded = normalize_alias_key(tag)
        if not tag or folded in tags:
            continue
        if len(tags) >= max_tags:
            raise SearchInputError(f"一次搜索最多 {max_tags} 个不同标签")
        tags[folded] = tag
    return tuple(tags.values()) or ("原创",)


def build_search_tag_groups(
    tags: tuple[str, ...], *, fuzzy: bool = False, max_aliases: int = 8,
) -> tuple[tuple[str, ...], ...]:
    """Build bounded AND groups; aliases within one group are OR targets."""
    if not tags:
        return (("原创",),)
    if not fuzzy:
        return tuple((tag,) for tag in tags)
    limit = max(1, max_aliases)
    return tuple(aliases_for(tag)[:limit] for tag in tags)


def resolve_source_modes(scope: str, *, authorized: bool) -> tuple[str, ...]:
    clean = str(scope or "safe")
    if clean == "safe":
        return ("safe",)
    if clean in {"r18", "r18g"}:
        if not authorized:
            raise SearchInputError("限制级搜索需要先完成Pixiv账户授权")
        # The website exposes one adult search stream. Classify its returned
        # xRestrict values locally while retaining separate scope snapshots.
        return ("r18",)
    if clean == "all":
        if not authorized:
            raise SearchInputError("全部范围包含R-18，需要先完成Pixiv账户授权")
        return ("safe", "r18")
    raise SearchInputError("不支持的安全范围")


def prefetch_item_count(page: int, *, per_page: int = 36, ahead: int = 3) -> int:
    return (max(1, int(page)) + max(0, int(ahead))) * max(1, int(per_page))


class ArtworkSearchResult(dict):
    """Keep the detail's visibility proof with the PID result until delivery."""

    def __init__(self, detail, payload: dict):
        super().__init__(payload)
        self.detail = detail


def search_artwork_result(
    artwork_id: str, scope: str, page: int, work_type: str, include_ai: bool,
    *, read_detail, check_cancelled, per_page: int, authorized: bool, authorization_epoch: int | None = None,
    cancel_event: threading.Event | None = None,
    date_range: SearchDateRange | None = None,
    refresh: bool = False,
) -> dict:
    check_cancelled(cancel_event)
    resolve_source_modes(scope, authorized=authorized)
    try:
        detail = read_detail(
            artwork_id,
            allow_r18=scope in {"r18", "r18g", "all"},
            authorization_epoch=authorization_epoch,
            cancel_event=cancel_event,
            require_thumb=True,
            refresh=refresh,
        )
    except ArtworkRatingError:
        detail = None
    check_cancelled(cancel_event)

    item = detail.item if detail is not None else None
    matches = item is not None and matches_content_mode(item.get("restriction"), scope)
    if matches and work_type != "all" and item.get("workType") != work_type:
        matches = False
    if matches and not include_ai and bool(item.get("aiGenerated")):
        matches = False
    if matches and date_range and not date_range.contains(item.get("date") or ""):
        matches = False

    requested_page = max(1, int(page))
    selected = [item] if matches and requested_page == 1 else []
    if artwork_id == TRACE_PID:
        trace_artwork_rows("pid", "detail", [item] if item is not None else [], mode=scope)
        trace_artwork_rows("pid", "result", selected, mode=scope, position=requested_page)
    label = str((item or {}).get("title") or f"Pixiv 作品 {artwork_id}")
    return ArtworkSearchResult(detail, {
        "tag": artwork_id, "tags": [], "label": label,
        "artist": str((item or {}).get("artist") or ""),
        "searchType": "pid", "targetArtworkId": artwork_id, "scope": scope,
        "total": int(matches), "reportedTotal": int(matches), "page": requested_page,
        "pages": 1, "pageNumbers": [1], "availablePages": [1],
        "preloadedThrough": 1, "items": selected, "perPage": per_page,
        "hasMore": False, "budgetExhausted": False, "truncatedDates": [],
        "workType": work_type, "includeAi": bool(include_ai),
        "mode": "pixiv-artwork-search",
    })


def build_result_page_rows(
    items: list[Any],
    *,
    base_index: int,
    current_page: int,
    complete_through: int,
    per_page: int = 36,
    ahead: int = 3,
) -> dict[int, list[Any]]:
    """Build only the retained page window from an absolute result sequence."""
    size = max(1, int(per_page))
    base = max(0, int(base_index))
    first_page = base // size + 1
    cache_through = min(
        max(1, int(current_page)) + max(0, int(ahead)),
        max(0, int(complete_through)),
    )
    rows: dict[int, list[Any]] = {}
    for page_number in range(first_page, cache_through + 1):
        start = (page_number - 1) * size - base
        if start >= 0:
            rows[page_number] = items[start:start + size]
    return rows


def result_window_trim_count(
    item_count: int,
    *,
    base_index: int,
    current_page: int,
    per_page: int = 36,
    keep_behind: int = 6,
) -> int:
    """Return how many leading items fall outside the backward page window."""
    size = max(1, int(per_page))
    oldest_page = max(1, int(current_page) - max(0, int(keep_behind)))
    trim_to = (oldest_page - 1) * size
    return min(max(0, int(item_count)), max(0, trim_to - max(0, int(base_index))))


@dataclass
class _PageSession:
    pages: dict[int, list[Any]] = field(default_factory=dict)


class SearchPageCache:
    """Bounded LRU of normalized pages, with a sliding backward window."""

    def __init__(self, *, keep_behind: int = 6, max_sessions: int = 12, max_pages: int = 16) -> None:
        self.keep_behind = max(0, int(keep_behind))
        self.max_sessions = max(1, int(max_sessions))
        self.max_pages = max(1, int(max_pages))
        self._sessions: OrderedDict[Hashable, _PageSession] = OrderedDict()
        self._lock = threading.RLock()

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()

    def drop(self, key: Hashable) -> None:
        with self._lock:
            self._sessions.pop(key, None)

    def store_pages(self, key: Hashable, current_page: int, pages: dict[int, Iterable]) -> None:
        with self._lock:
            session = self._sessions.pop(key, _PageSession())
            for page, items in pages.items():
                number = max(1, int(page))
                session.pages.pop(number, None)
                session.pages[number] = list(items)
            oldest = max(1, int(current_page) - self.keep_behind)
            session.pages = {page: items for page, items in session.pages.items() if page >= oldest}
            while len(session.pages) > self.max_pages:
                stale = next(page for page in session.pages if page != current_page)
                del session.pages[stale]
            self._sessions[key] = session
            while len(self._sessions) > self.max_sessions:
                self._sessions.popitem(last=False)

    def get_page(self, key: Hashable, page: int) -> list[Any] | None:
        with self._lock:
            session = self._sessions.pop(key, None)
            if session is None:
                return None
            self._sessions[key] = session
            number = max(1, int(page))
            items = session.pages.pop(number, None)
            if items is not None:
                session.pages[number] = items
            return list(items) if items is not None else None

    def available_pages(self, key: Hashable) -> list[int]:
        with self._lock:
            session = self._sessions.get(key)
            return sorted(session.pages) if session else []
