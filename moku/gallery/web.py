# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
"""Web search reads. The account, filters and snapshot identify a shared window."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from dataclasses import dataclass
import threading
import time

from moku.pixiv_adapter import (
    PixivPolicyError, RESTRICTED_CONTENT, build_search_url, matches_content_mode, tag_matcher,
    JST, publication_day_upper_bound, publication_keys, search_response_block,
)
from moku.pixiv_read_trace import TRACE_PID, trace_artwork_rows
from moku.gallery.search import SearchDateRange, build_search_tag_groups, parse_search_tags, prefetch_item_count
from moku.gallery.sessions import MAX_HISTORY_SOURCES, SEARCH_PER_PAGE, SearchSessions

MAX_HISTORY_REQUESTS = 24
MAX_HISTORY_SECONDS = 45.0
MAX_USER_SEARCH_REQUESTS = 8
MAX_USER_SEARCH_SECONDS = 40.0


def _pagination(block, size):
    """Infer a missing page count, but never equate a missing total with zero."""
    total = int(block["total"]) if block.get("total") is not None else None
    pages = int(block.get("lastPage") or 0)
    if not pages and size:
        if total is None:
            raise PixivPolicyError("Pixiv 未返回可用的分页信息，请重试")
        pages = (total + size - 1) // size
    pages = min(10, pages)
    capped = pages == 10 if total is None else total > pages * size
    return total, pages, capped


def _queue_window(state: dict, *, latest: bool) -> None:
    epoch, end = state["minDate"], state["nextEnd"]
    if end < epoch:
        state["exhausted"] = True
        return
    # An undated listing spans all history until Pixiv caps its pagination.
    start = None if latest else max(epoch, end - timedelta(days=29))
    state["queue"].append({"start": start, "end": end, "initialized": False})
    state["nextEnd"] = (start or epoch) - timedelta(days=1)


def _history_unread_bound(state: dict) -> tuple[str, int | None] | None:
    if state["exhausted"]:
        return None
    if state["queue"]:
        window = state["queue"][0]
        return window.get("unreadBound", (publication_day_upper_bound(window["end"]), None))
    next_end = state["nextEnd"]
    return (publication_day_upper_bound(next_end), None) if next_end >= state["minDate"] else None


def _unread_bound_key(bound: tuple[str, int | None]) -> tuple[str, int | float]:
    return bound[0], float("inf") if bound[1] is None else bound[1]


def _newest_unread_bound(session: dict, sources: list, initial_bound: tuple[str, None]):
    bounds = [
        session["sourceBounds"].get(source, initial_bound)
        for source in sources if not session["sourceDone"].get(source)
    ]
    return max((bound for bound in bounds if bound is not None), key=_unread_bound_key, default=None)


@contextmanager
def _allocated_search_source_budget(budget: dict, remaining_sources: int):
    """Reserve a fair share while retaining the shared request/time totals."""
    now = time.monotonic()
    count = max(1, remaining_sources)
    remaining_requests = max(0, MAX_HISTORY_REQUESTS - budget["requests"])
    remaining_seconds = max(0.0, budget["started"] + MAX_HISTORY_SECONDS - now)
    budget["requestLimit"] = min(
        MAX_HISTORY_REQUESTS, budget["requests"] + max(1, remaining_requests // count),
    )
    budget["deadline"] = now + remaining_seconds / count
    try:
        yield
    finally:
        budget.pop("requestLimit", None)
        budget.pop("deadline", None)


def _search_sort_key(item: dict) -> tuple[str, int]:
    try:
        artwork_number = int(item.get("id") or 0)
    except (TypeError, ValueError):
        artwork_number = 0
    return str(item.get("sortDate") or item.get("date") or ""), artwork_number


@dataclass(frozen=True, kw_only=True)
class WebSearchPage:
    sessions: SearchSessions
    normalize: Callable
    scope: str
    page: int
    work_type: str
    include_ai: bool
    fuzzy: bool
    epoch: int | None
    date_range: SearchDateRange | None
    snapshot_id: str
    cancel_event: threading.Event | None
    prefetch: bool
    prefetch_ahead: int

    def key(self, *source) -> tuple:
        key = (*source, self.scope, self.work_type, bool(self.include_ai), bool(self.fuzzy))
        if self.epoch is not None:
            key += (("account", self.epoch),)
        if self.date_range is not None:
            key += (self.date_range,)
        if self.snapshot_id:
            key += (("snapshot", self.snapshot_id),)
        return key

    @property
    def target_size(self) -> int:
        return prefetch_item_count(self.page, per_page=SEARCH_PER_PAGE, ahead=self.prefetch_ahead if self.prefetch else 0)

    def matches(self, item: dict) -> bool:
        return (matches_content_mode(item["restriction"], self.scope)
                and (self.work_type == "all" or item["workType"] == self.work_type)
                and (self.include_ai or not item["aiGenerated"]))

    def artist(self, query_kind, target, user_id, resolved_name, *, load_ids, load_works) -> dict:
        page, desired_items, cancel_event = self.page, self.target_size, self.cancel_event
        session_key = self.key("user", query_kind, target.casefold(), user_id)
        options = {} if cancel_event is None else {"cancel_event": cancel_event}
        with self.sessions.read(session_key, self.epoch, cancel_event) as reader:
            session = reader.window(page, desired_items)
            result_index = session["identityIndex"]
            if "profileIds" not in session or session.get("targetUserId") != user_id:
                profile_ids = load_ids(user_id, work_type=self.work_type, **options)
                trace_artwork_rows("web-author", "upstream-index", profile_ids, mode=self.scope)
                with reader.commit():
                    session["profileIds"] = profile_ids
                    session["profileOffset"] = 0
                    session["targetUserId"] = user_id
                    session["artist"] = resolved_name
            ids = session["profileIds"]
            request_started = time.monotonic()
            request_count = 0
            while (
                result_index.emitted_count < desired_items
                and int(session["profileOffset"]) < len(ids)
                and request_count < MAX_USER_SEARCH_REQUESTS
                and time.monotonic() - request_started < MAX_USER_SEARCH_SECONDS
            ):
                self.sessions.check_cancelled(cancel_event)
                start = int(session["profileOffset"])
                batch_ids = ids[start:start + 48]
                raw_rows = load_works(user_id, batch_ids, **options)
                self.sessions.check_cancelled(cancel_event)
                # Commit the cursor only after the request and basic response-shape
                # validation succeed. Transient failures must retry this same batch.
                request_count += 1
                incoming: list[dict] = []
                for raw in raw_rows:
                    try:
                        candidate = self.normalize(
                            raw, allow_r18=self.scope != "safe", logged_in=self.epoch is not None,
                        )
                    except PixivPolicyError:
                        continue
                    if candidate["userId"] != user_id or not self.matches(candidate):
                        continue
                    if self.date_range and not self.date_range.contains(candidate["date"]):
                        continue
                    incoming.append(candidate)
                if TRACE_PID in batch_ids:
                    trace_artwork_rows("web-author", "upstream", raw_rows, mode=self.scope, position=start)
                    trace_artwork_rows("web-author", "after-filter", incoming, mode=self.scope, position=start)
                incoming.sort(key=_search_sort_key, reverse=True)
                with reader.commit():
                    committed = result_index.append_results(incoming)
                    session["items"].extend(committed)
                    # Row conversion is part of consuming this batch. Do not skip the
                    # IDs if an unexpected malformed field aborts conversion midway.
                    session["profileOffset"] = start + len(batch_ids)

            loaded = result_index.emitted_count
            exhausted = int(session["profileOffset"]) >= len(ids)
            budget_exhausted = not exhausted and (
                request_count >= MAX_USER_SEARCH_REQUESTS
                or time.monotonic() - request_started >= MAX_USER_SEARCH_SECONDS
            )
            authorized_items, available_pages, preloaded_through = reader.publish(
                page, loaded, exhausted or budget_exhausted, prefetch=self.prefetch,
            )
            artist = str(session.get("artist") or resolved_name or f"Pixiv 用户 {user_id}")
            trace_artwork_rows("web-author", "result" if request_count else "cached-result",
                               authorized_items, mode=self.scope, position=page)
            return {
                "tag": target, "tags": [], "label": artist,
                "artist": artist, "searchType": query_kind, "targetUserId": user_id, "scope": self.scope,
                "total": loaded, "reportedTotal": len(ids), "page": page,
                "pages": available_pages[-1] if available_pages else 1,
                "pageNumbers": available_pages, "availablePages": available_pages,
                "preloadedThrough": preloaded_through,
                "items": authorized_items, "perPage": SEARCH_PER_PAGE,
                "hasMore": not exhausted or loaded > page * SEARCH_PER_PAGE,
                "budgetExhausted": budget_exhausted, "truncatedDates": [],
                "workType": self.work_type, "includeAi": bool(self.include_ai),
                "mode": "pixiv-user-search",
                "snapshotId": self.snapshot_id,
            }

    def _read_source(self, session_key, tag, mode, need_count, budget, fetch):
        with self.sessions.source(tag, mode, session_key, self.date_range) as state:
            def budget_available() -> bool:
                return (budget["requests"] < budget["requestLimit"]
                        and time.monotonic() < min(budget["started"] + MAX_HISTORY_SECONDS, budget["deadline"]))

            while state.get("baseOffset", 0) + len(state["items"]) < need_count and not state["exhausted"]:
                self.sessions.check_cancelled(self.cancel_event)
                if not budget_available():
                    break
                if not state["queue"]:
                    _queue_window(state, latest=self.work_type != "all" and self.date_range is None)
                    if not state["queue"]:
                        break
                window = state["queue"][0]
                page = window.get("page", 1)
                budget["requests"] += 1
                url = build_search_url(tag, page, mode=mode, start_date=window["start"],
                                       end_date=window["end"], work_type=self.work_type)
                block = search_response_block(fetch(url, self.cancel_event), self.work_type)
                rows = block["data"]
                latest = window["start"] is None
                split = False
                if not window["initialized"]:
                    total, pages, capped = _pagination(block, len(rows))
                    split = not latest and capped and window["start"] < window["end"]
                candidates = []
                if not split or mode == "r18":
                    for raw in rows:
                        try:
                            candidate = self.normalize(raw, allow_r18=mode == "r18", logged_in=self.epoch is not None)
                        except PixivPolicyError:
                            continue
                        candidates.append(candidate)
                        if split and candidate["restriction"] in RESTRICTED_CONTENT:
                            break
                if not window["initialized"]:
                    if mode == "r18" and (total or rows) and not any(
                        item["restriction"] in RESTRICTED_CONTENT for item in candidates
                    ):
                        raise PixivPolicyError("账号设置不允许限制级搜索，或 Pixiv 未返回可用内容")
                    if split:
                        span = (window["end"] - window["start"]).days
                        mid = window["start"] + timedelta(days=span // 2)
                        newer = {"start": mid + timedelta(days=1), "end": window["end"], "initialized": False}
                        older = {"start": window["start"], "end": mid, "initialized": False}
                        state["queue"][0:1] = [newer, older]
                        continue
                    window.update({"initialized": True, "page": page, "pages": pages})
                    if latest:
                        window["remaining"] = total
                        window["capped"] = capped
                        state["emptyListing"] = total == 0 and not rows and pages <= 1
                    elif capped:
                        state["truncatedDates"].append(window["start"].isoformat())
                for candidate in candidates:
                    artwork_id = candidate["id"]
                    if artwork_id in state["ids"]:
                        continue
                    if self.date_range and not self.date_range.contains(candidate["date"]):
                        continue
                    if mode == "r18" and candidate["restriction"] not in RESTRICTED_CONTENT:
                        continue
                    state["ids"].add(artwork_id)
                    state["items"].append(candidate)
                # date_d bounds publication time, not ID order within one timestamp.
                # Real timestamps let the first batch confirm a useful prefix;
                # day-only values conservatively keep that day's tie pending.
                if rows and isinstance(rows[-1], dict):
                    last = rows[-1]
                    last_day, last_stamp = publication_keys(last.get("createDate"))
                    last_id = str(last.get("id") or "")
                    if last_day and last_id.isascii() and last_id.isdigit():
                        window["unreadBound"] = (last_stamp or publication_day_upper_bound(last_day), None)
                if latest and window["remaining"] is not None:
                    window["remaining"] -= len(rows)
                    window["capped"] = window["remaining"] > 0
                window["page"] += 1
                if window["page"] > window["pages"]:
                    state["queue"].pop(0)
                    if latest and window["capped"]:
                        # Include the last day to retain ties. Reuse the dated
                        # splitter and deduplicate the overlap in the same index.
                        bound = window.get("unreadBound")
                        end = date.fromisoformat(bound[0][:10]) if bound else window["end"]
                        state["queue"].append({"start": state["minDate"], "end": end, "initialized": False})
                    if not state["queue"] and state["nextEnd"] < state["minDate"]:
                        state["exhausted"] = True

        base = int(state.get("baseOffset", 0))
        offset = max(base, self.sessions.source_offset(session_key, tag, mode))
        start = min(len(state["items"]), max(0, offset - base))
        rows = list(state["items"][start:])
        has_more = not state["exhausted"] or bool(state["queue"])
        return {
            "rows": rows,
            "nextOffset": base + len(state["items"]),
            "emptyListing": state.get("emptyListing", False),
            "hasMore": has_more,
            "truncatedDates": list(state.get("truncatedDates") or []),
            "upperBound": _history_unread_bound(state),
        }

    def tags(self, text, modes, *, fetch, authorize_images, sort_source_generation,
             account_bound=False, search_revision=None, check_source=None) -> dict:
        tags = parse_search_tags(text)
        max_aliases = max(
            1,
            min(8, MAX_HISTORY_SOURCES // max(1, len(tags) * len(modes))),
        )
        tag_groups = build_search_tag_groups(tags, fuzzy=self.fuzzy, max_aliases=max_aliases)
        page, desired_items = self.page, self.target_size
        session_key = self.key("tags", tag_groups)
        if search_revision is not None:
            session_key += (("web-search", search_revision),)
        with self.sessions.read(session_key, self.epoch, self.cancel_event, check_source=check_source) as reader:
            session = reader.window(page, desired_items)
            if sort_source_generation and sort_source_generation != session["identity"]:
                return {"sourceChanged": True, "sourceGeneration": session["identity"]}
            result_index = session["identityIndex"]
            absolute_loaded = result_index.emitted_count
            budget = {"started": time.monotonic(), "requests": 0}
            source_tags = tuple(dict.fromkeys(alias for group in tag_groups for alias in group))
            sources = [(tag, mode) for tag in source_tags for mode in modes]
            end_day = self.date_range.end if self.date_range else datetime.now(JST).date()
            initial_bound = (publication_day_upper_bound(end_day), None)
            literal_and = not self.fuzzy and len(tag_groups) > 1
            matches_tags = tag_matcher(tag_groups)

            def emit_ready():
                ready = result_index.take_ready(
                    _newest_unread_bound(session, sources, initial_bound),
                    max(60, desired_items - absolute_loaded),
                )
                session["items"].extend(ready)

            # Drain the previous page once. Each new batch already drains its
            # own ready rows while committing the source offsets below.
            if absolute_loaded < desired_items and result_index.pending_count:
                with reader.commit():
                    emit_ready()
                absolute_loaded = result_index.emitted_count
            rounds = 0
            while absolute_loaded < desired_items and rounds < MAX_HISTORY_REQUESTS:
                self.sessions.check_cancelled(self.cancel_event)
                missing = desired_items - absolute_loaded
                # Foreground reads only the useful page target. Background prefetch
                # may over-read to absorb filtered rows without delaying first paint.
                per_source = max(
                    SEARCH_PER_PAGE,
                    (missing * (2 if self.prefetch else 1) + len(sources) - 1) // len(sources),
                )
                incoming: list[dict] = []
                offsets: dict[tuple[str, str], int] = {}
                source_done: dict[tuple[str, str], bool] = {}
                source_bounds: dict[tuple[str, str], tuple[str, int | None] | None] = {}
                source_anchors = dict(session["sourceAnchors"])
                empty_listings = set(session.get("emptyListings", ()))
                round_truncated_dates: set[str] = set()
                any_more = False
                any_rows = False
                cursor = int(session.get("sourceCursor", 0)) % len(sources)
                ordered_sources = list(enumerate(sources))
                ordered_sources = ordered_sources[cursor:] + ordered_sources[:cursor]
                newest_bound = _newest_unread_bound(session, sources, initial_bound)
                pending_sources = [
                    entry for entry in ordered_sources
                    if not session["sourceDone"].get(entry[1])
                    and (newest_bound is None or _unread_bound_key(
                        session["sourceBounds"].get(entry[1], initial_bound)
                    ) == _unread_bound_key(newest_bound))
                ]
                next_source_cursor = cursor
                for index, (source_index, (tag, mode)) in enumerate(pending_sources):
                    self.sessions.check_cancelled(self.cancel_event)
                    source_key = (tag, mode)
                    if source_done.get(source_key):
                        continue
                    absolute_offset = self.sessions.source_offset(session_key, tag, mode)
                    requests_before = budget["requests"]
                    with _allocated_search_source_budget(budget, len(pending_sources) - index):
                        source = self._read_source(session_key, tag, mode, absolute_offset + per_source, budget, fetch)
                    if budget["requests"] > requests_before:
                        next_source_cursor = (source_index + 1) % len(sources)
                    round_truncated_dates.update(source["truncatedDates"])
                    source_done[source_key] = not source["hasMore"]
                    offsets[source_key] = max(absolute_offset, source["nextOffset"])
                    any_more = any_more or source["hasMore"]
                    any_rows = any_rows or bool(source["rows"])
                    for candidate in source["rows"]:
                        if self.matches(candidate) and matches_tags(candidate.get("tags") or []):
                            incoming.append(candidate)
                            if literal_and and mode not in source_anchors:
                                # Every strict-AND match occurs in each literal tag
                                # stream. Once one confirms the intersection, the
                                # other streams in this scope are redundant.
                                source_anchors[mode] = tag
                    source_bounds[source_key] = source["upperBound"]
                    # An empty alias alone says nothing about its siblings. Only
                    # a whole required group can rule out this content mode.
                    if source["emptyListing"]:
                        empty_listings.add(source_key)
                    impossible = source["emptyListing"] and any(
                        all((alias, mode) in empty_listings for alias in group) for group in tag_groups
                    )
                    if impossible or mode in source_anchors:
                        for other_tag, other_mode in sources:
                            if other_mode == mode and (impossible or other_tag != source_anchors[mode]):
                                source_done[(other_tag, other_mode)] = True
                                source_bounds[(other_tag, other_mode)] = None
                incoming.sort(key=_search_sort_key, reverse=True)
                with reader.commit():
                    # The source can only advance after its rows are in the index.
                    result_index.add(incoming)
                    session["truncatedDates"].update(round_truncated_dates)
                    session["sourceDone"].update(source_done)
                    session["sourceBounds"].update(source_bounds)
                    session["sourceAnchors"] = source_anchors
                    session["emptyListings"] = empty_listings
                    session["sourceCursor"] = next_source_cursor
                    session["sourceOffsets"].update(offsets)
                    emit_ready()
                for source_tag, source_mode in offsets:
                    self.sessions.trim_source(session_key, source_tag, source_mode)
                absolute_loaded = result_index.emitted_count
                rounds += 1
                if not any_rows or (not any_more and not incoming):
                    break
                if budget["requests"] >= MAX_HISTORY_REQUESTS:
                    break

            # This reader owns the per-key lock. Publication rechecks the
            # session, authorization and cancellation under the shared guard.
            loaded = absolute_loaded
            has_more = any(not session["sourceDone"].get(source) for source in sources) or bool(result_index.pending_count)
            budget_exhausted = has_more and loaded < desired_items
            ordering_pending = bool(budget_exhausted and result_index.pending_count
                                    and _newest_unread_bound(session, sources, initial_bound) is not None)
            authorized_items, available_pages, preloaded_through = reader.publish(
                page, loaded, budget_exhausted or not has_more,
                prefetch=self.prefetch, authorize_images=authorize_images, account_bound=account_bound,
            )
            has_more = loaded > page * SEARCH_PER_PAGE or has_more
            return {
                "tag": "；".join(tags), "tags": list(tags), "tagGroups": [list(group) for group in tag_groups], "scope": self.scope,
                "total": loaded, "reportedTotal": None,
                "page": page, "pages": available_pages[-1] if available_pages else 1,
                "pageNumbers": available_pages, "availablePages": available_pages,
                "preloadedThrough": preloaded_through,
                "items": authorized_items, "perPage": SEARCH_PER_PAGE, "hasMore": has_more,
                "budgetExhausted": budget_exhausted,
                "orderingPending": ordering_pending,
                "truncatedDates": sorted(session["truncatedDates"], reverse=True),
                "workType": self.work_type, "includeAi": bool(self.include_ai), "fuzzy": bool(self.fuzzy),
                "snapshotId": self.snapshot_id,
                **({"sourceGeneration": session["identity"]} if sort_source_generation is not None else {}),
                "mode": "pixiv-authorized-all" if self.scope == "all" else (
                    "pixiv-authorized-" + self.scope if self.scope in RESTRICTED_CONTENT else "pixiv-public-history"
                ),
            }
