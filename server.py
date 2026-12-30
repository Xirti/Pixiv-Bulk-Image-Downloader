# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
from __future__ import annotations

import json
import queue
import hashlib
import hmac
import http.client
import logging
import os
import re
import random
import select
import shutil
import tempfile
import urllib.parse
import urllib.request
import urllib.error
import time
import secrets
import sqlite3
import socket
import threading
import winreg
from collections.abc import Callable
from contextlib import ExitStack, contextmanager, nullcontext
from contextvars import ContextVar
from contextvars import copy_context
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeoutError
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import partial
from io import BytesIO
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path
from typing import BinaryIO

from moku import library_directory
from moku.accounts.auth_method import AuthMethod
from moku.accounts.auth_store import (
    SessionRevision,
    session_revision_path,
    adopt_persistent_session,
    delete_session,
    forget_local_session,
    read_session,
    session_cookie_header as web_session_cookie_header,
    store_session,
    validate_session_value,
)
from moku.accounts.authorization import AccountAuthorization
from moku.accounts.client import AccountError, ACCOUNT_REQUEST_CHECK
from moku.accounts.cloud_actions import CloudActions, CloudActionError, validate_target, validate_intent
from moku.accounts.cloud_state import (
    CloudState, NamingConflictError, ScanConflictError, parse_preference_update,
)
from moku.accounts.pages import AccountPages, ACCOUNT_CACHE_ONLY, HomepageIdentity, source_body
from moku.accounts.web_cloud import WebCloudTransport, WebDisplaySettings
from moku.desktop.folder_picker import select_folder
from moku.desktop.login_context import load_login_context, parse_login_context, save_login_context
from moku.downloads.admission import DownloadAdmission
from moku.downloads.batch import DownloadGroup, finish_download, publish_download, select_download
from moku.downloads.catalog import LocalCatalog
from moku.downloads.execution import DownloadExecutionBusy
from moku.downloads.history import DownloadHistory
from moku.downloads.media import (
    image_extension, ugoira_zip_members, verify_download_image, verify_source_frames,
)
from moku.downloads.naming import NamingRule, artwork_file_stem
from moku.downloads.pipeline import DownloadAhead, consume_downloads, stream_downloads
from moku.downloads.plan import DownloadPlan
from moku.downloads.publish import (
    PublishedFileOwnership, create_staged_file,
    reject_reparse_components, secure_staging_directory,
)
from moku.downloads.requests import DownloadRequestError, DownloadRequests
from moku.downloads.session import DownloadIdentity, DownloadSession, run_download
from moku.downloads.ugoira import (
    MAX_ARCHIVE_BYTES as MAX_UGOIRA_BYTES, MAX_EXPANDED_BYTES as MAX_UGOIRA_TEMP_BYTES,
    UgoiraCancelledError, UgoiraExportError, export_formats, export_ugoira, require_mp4_encoder,
)
from moku.downloads.workspace import (
    BasketRevisionConflict, TaskConflictError, TaskCapacityError, WorkspaceCapacityError,
    WorkspaceStore, account_scope,
)
from moku.gallery.app import AppGallery, number as app_number, validate_app_artwork
from moku.gallery.artists import ArtistService
from moku.gallery.artwork import ArtworkResources, DetailPublication
from moku.gallery.discovery import DiscoveryService, DiscoveryInputError, FilteredDiscoveryPage
from moku.gallery.popularity import PopularityService
from moku.gallery.previews import PreviewBusyError, PreviewCancelledError, PreviewResources
from moku.gallery.requests import (
    MAX_TRACKED_SEARCH_REQUESTS, SEARCH_CANCELLED,
    SEARCH_CANCEL_TOMBSTONE_SECONDS, SEARCH_REQUESTS, SearchCancelledError,
    SearchRequestConflictError, SearchRequestLimitError, cancel_all_search_requests,
    cancel_search_request, parse_search_snapshot_id, promote_read_request,
    register_search_request, release_search_request, search_request_publication, track_search_request,
)
from moku.gallery.search import (
    ArtworkSearchResult, SearchDateRange, SearchInputError, SearchQuery,
    parse_search_date_range, parse_search_query, resolve_source_modes, search_artwork_result,
)
from moku.gallery.sessions import (
    AuthorizationRevokedError, SEARCH_PER_PAGE, SEARCH_PREFETCH_AHEAD,
    SearchSessions,
)
from moku.gallery.web import WebSearchPage
from moku.http_routes import (
    DESKTOP_AUTH_PATHS, POST_ROUTES, catalog_response, history_response, query_values, statistics_response,
)
from moku.lookup.search import SourceSearch, SourceSearchError, MAX_UPLOAD
from moku.network.browser_profile import load_browser_profile
from moku.network.browser_transport import BrowserTransport, reject_pixiv_redirect
from moku.network.budget import (
    ANIMATION_DOWNLOAD_SECONDS, MAX_DOWNLOAD_SLOTS, SharedRequestBudget, priority_value,
)
from moku.network.config import normalize_loopback_proxy, StrictLoopbackProxyHandler
from moku.network.coordinator import (
    REQUEST_PRIORITY, RequestCoordinator, RequestDeferredError, RequestBlockedError,
    authentication_recovery,
)
from moku.network.transport import PIXIV_HTTP_CLIENTS, PooledOpener, classify_network_error
from moku.pixiv_adapter import (
    ArtworkRatingError, ArtworkVisibilityError, PixivPolicyError, build_download_context,
    build_ugoira_meta_url, build_user_profile_all_url, build_user_profile_works_url,
    is_allowed_pixiv_url, normalize_detail, normalize_search_item,
    CONTENT_MODES, RESTRICTED_CONTENT, bookmark_count, matches_content_mode, profile_work_rows,
    resolve_web_path, should_retry_status, valid_pixiv_id, validate_web_artwork, web_detail_id,
)
from moku.read_scope import ReadScopes, SearchReadPolicy, read_priority
from moku.updates.manager import AppUpdates, UpdateError
from runtime_identity import compute_code_generation
from version import __version__


ROOT = Path(__file__).resolve().parent
WEB = ROOT / "web"
LIBRARY = library_directory()
DOWNLOADS = ROOT / "downloads"
DOWNLOADS.mkdir(exist_ok=True)
LOGIN_CONTEXT = load_login_context(LIBRARY / "login-context.json")
SEARCH_REMOTE_TIMEOUT_SECONDS = 12.0
MAX_SEARCH_NETWORK_WORKERS = 4
SEARCH_NETWORK_POLL_SECONDS = 0.05
MAX_ACTIVE_DOWNLOAD_TASKS = 2
PROTOCOL_VERSION = 5
APPLICATION_ID = "MOKU.PixivTagGallery"
CODE_GENERATION = os.getenv("MOKU_CODE_GENERATION") or compute_code_generation()
INSTANCE_ID = os.getenv("MOKU_INSTANCE_ID") or secrets.token_hex(16)
REQUEST_TOKEN = secrets.token_urlsafe(32)
_VIEW_DATE_SECRET = secrets.token_bytes(32)
DESKTOP_AUTH_TOKEN = os.getenv("MOKU_DESKTOP_AUTH_TOKEN") or secrets.token_urlsafe(32)
DESKTOP_AUTH_HEADER = "X-MOKU-Desktop-Capability"
BACKEND_STOP = threading.Event()
FOLDER_PICKER_LOCK = threading.Lock()
# Single-artwork and batch requests share this process-wide limiter. The HTTP
# server may create many request threads, but only a small bounded number may
# consume Pixiv bandwidth and local staging/publish resources at once.
WORKSPACE_STORE = WorkspaceStore(LIBRARY / "workspace.sqlite3")
DOWNLOAD_HISTORY = DownloadHistory(LIBRARY / "downloads.sqlite3")
DOWNLOAD_REQUESTS = DownloadRequests(path=LIBRARY / "requests.sqlite3",
                                     workspace=WORKSPACE_STORE, history=DOWNLOAD_HISTORY)
LOCAL_CATALOG = LocalCatalog(LIBRARY / "catalog.sqlite3")
GUIDE_SEEN_MARKER = LIBRARY / "guide-v1.seen"
REQUEST_COORDINATOR = RequestCoordinator(LIBRARY / "request-settings.json", shared=SharedRequestBudget())
SOURCE_SEARCH = SourceSearch(LIBRARY / "source-search", proxy=lambda: configured_loopback_proxy())
APP_UPDATES = AppUpdates(LIBRARY / "app-updates.json")
DOWNLOAD_AHEAD = DownloadAhead(capacity=2)
DOWNLOAD_ADMISSION = DownloadAdmission(
    updates=APP_UPDATES, ahead=DOWNLOAD_AHEAD,
    network_ready=lambda: ensure_network_opener_current(), capacity=MAX_ACTIVE_DOWNLOAD_TASKS,
)
MAX_AHEAD_BYTES = 1024 * 1024 * 1024


def workspace_scope() -> str:
    return workspace_ownership()[0]


def workspace_ownership() -> tuple[str, str | None]:
    if AUTH_METHOD.get() == "app":
        uid = ACCOUNTS.account().snapshot()["uid"]
        return (account_scope(uid) if uid else "public"), None
    cookie = session_cookie_header().get("Cookie", "")
    if not cookie:
        return "public", None
    user = re.match(r"PHPSESSID=(\d+)_", cookie)
    if user:
        return account_scope(user[1]), None
    provisional = account_scope(cookie)
    confirmed = WORKSPACE_STORE.confirmed_web_scope(provisional)
    return (confirmed, provisional) if confirmed else (provisional, None)


def session_cookie_header():
    return web_session_cookie_header() if AUTH_METHOD.get()=="web" else {}
# Search requests run through a small process-wide pool. A cancelled HTTP
# handler can stop waiting immediately even if urllib is still establishing a
# connection, while the worker cap prevents abandoned connects from piling up.
SEARCH_NETWORK_SLOTS = threading.BoundedSemaphore(MAX_SEARCH_NETWORK_WORKERS)
SEARCH_NETWORK_POOL = ThreadPoolExecutor(
    max_workers=MAX_SEARCH_NETWORK_WORKERS,
    thread_name_prefix="moku-pixiv-search",
)
HTTP_LOG = logging.getLogger("moku.http")


def _is_loopback_host(value: str) -> bool:
    text = str(value or "").strip()
    if not text:
        return False
    try:
        parsed = urllib.parse.urlsplit("//" + text)
    except ValueError:
        return False
    if parsed.username or parsed.password or parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
        return False
    return (parsed.hostname or "").lower().rstrip(".") in {"127.0.0.1", "localhost", "::1"}


def trusted_local_request(handler) -> bool:
    try:
        if handler.client_address[0] not in {"127.0.0.1", "::1"}:
            return False
    except (AttributeError, IndexError, TypeError):
        return False
    request_host = str(handler.headers.get("Host") or "").strip()
    if not _is_loopback_host(request_host):
        return False
    if str(handler.headers.get("Sec-Fetch-Site") or "").strip().lower() == "cross-site":
        return False
    origin = str(handler.headers.get("Origin") or "").strip()
    if not origin:
        return True
    try:
        parsed = urllib.parse.urlparse(origin)
        return (
            parsed.scheme == "http"
            and not parsed.username
            and not parsed.password
            and parsed.path in {"", "/"}
            and str(parsed.netloc).lower() == request_host.lower()
            and _is_loopback_host(parsed.netloc)
        )
    except ValueError:
        return False


def validate_mutating_request(handler) -> tuple[int, str] | None:
    """Authorize browser and local automation POST requests before side effects."""
    if not trusted_local_request(handler):
        return 403, "请求只允许本机同源界面调用"
    if not valid_request_token(handler):
        return 403, "请求授权令牌无效"
    if str(handler.headers.get_content_type() or "").lower() != "application/json":
        return 415, "请求必须使用 application/json"
    return None


def validate_desktop_auth_request(handler) -> tuple[int, str] | None:
    """Authorize native-host auth IPC without exposing its capability to JS."""
    if not trusted_local_request(handler):
        return 403, "桌面认证只允许本机调用"
    supplied = str(handler.headers.get(DESKTOP_AUTH_HEADER) or "")
    if not supplied or not supplied.isascii() or not hmac.compare_digest(supplied, DESKTOP_AUTH_TOKEN):
        return 403, "桌面认证能力无效"
    if str(handler.headers.get_content_type() or "").lower() != "application/json":
        return 415, "请求必须使用 application/json"
    return None


def valid_request_token(handler) -> bool:
    supplied = str(handler.headers.get("X-MOKU-Request-Token") or "")
    return bool(supplied) and supplied.isascii() and hmac.compare_digest(supplied, REQUEST_TOKEN)


def health_request_may_disclose_token(handler) -> bool:
    """Only same-origin browser traffic may receive the process capability."""
    if not trusted_local_request(handler):
        return False
    fetch_site = str(handler.headers.get("Sec-Fetch-Site") or "").strip().lower()
    origin = str(handler.headers.get("Origin") or "").strip()
    return fetch_site in {"same-origin", "same-site"} or bool(origin)


class LocalThreadingHTTPServer(ThreadingHTTPServer):
    request_queue_size = 64
    daemon_threads = True
    block_on_close = False

    def __init__(self, *args, **kwargs):
        self._download_idle = threading.Condition()
        self._download_jobs: set[threading.Event] = set()
        self._closing_downloads = False
        super().__init__(*args, **kwargs)

    def downloading(self) -> bool:
        with self._download_idle:
            return bool(self._download_jobs)

    @contextmanager
    def download_job(self):
        cancel = threading.Event()
        with self._download_idle:
            if self._closing_downloads:
                raise DownloadRequestError("应用正在退出，下载任务已暂停", 503)
            self._download_jobs.add(cancel)
        try:
            yield cancel
        finally:
            with self._download_idle:
                self._download_jobs.remove(cancel)
                self._download_idle.notify_all()

    def server_close(self):
        with self._download_idle:
            self._closing_downloads = True
            for cancel in self._download_jobs:
                cancel.set()
        DOWNLOAD_AHEAD.close()
        with self._download_idle:
            self._download_idle.wait_for(lambda: not self._download_jobs)
        super().server_close()


PIXIV_HEADERS = {"Referer": "https://www.pixiv.net/", "User-Agent": "Mozilla/5.0 PixivTagGallery/0.1", "Accept-Language": LOGIN_CONTEXT.accept_language}
MAX_REMOTE_BYTES = 40 * 1024 * 1024
SEARCH_SESSION_LOCKS_GUARD = threading.RLock()
AUTHORIZATION_GENERATION = 0
SHARED_LOGOUT = SessionRevision(session_revision_path())
SHARED_WEB_SESSION = SessionRevision(SHARED_LOGOUT.path.with_name("pixiv-web-session-revision"),
                                    guard_path=SHARED_LOGOUT.path)
SHARED_APP_SESSION = SessionRevision(SHARED_LOGOUT.path.with_name("pixiv-app-session-revision"),
                                    guard_path=SHARED_LOGOUT.path)
LOCAL_WEB_SESSION_REVISION = ""
LOCAL_APP_SESSION_REVISION = ""
with SHARED_LOGOUT.guard():
    LOCAL_LOGOUT_REVISION = SHARED_LOGOUT.read()
    AUTH_METHOD = AuthMethod(LIBRARY / "auth-method.json")
BROWSING_GENERATION = 0
OBSERVED_WEB_POLICY = None
BROWSING_REQUEST_GENERATION = ContextVar("browsing_request_generation", default=None)
AUTHORIZATION_ACTIVE = False
UGOIRA_RESOURCES = PreviewResources()
DETAIL_RESOURCES = PreviewResources(max_bytes=8 * 1024 * 1024, max_loads=32, max_workers=4)


def tracked_search_request(request_id: str):
    return track_search_request(request_id, raise_if_search_cancelled)


def raise_if_search_cancelled(cancel_event: threading.Event | None) -> None:
    check_browsing_request()
    if BACKEND_STOP.is_set() or cancel_event is not None and cancel_event.is_set():
        raise SearchCancelledError("搜索已取消")


def assert_read_current(cancel_event: threading.Event | None, generation: int,
                        authorization_epoch: int | None = None) -> None:
    if BROWSING_REQUEST_GENERATION.get() is not None:
        with SEARCH_SESSION_LOCKS_GUARD:
            if _observe_web_policy():
                raise AccountError("settings_pending", "浏览设置正在核对，请稍后刷新。")
    raise_if_search_cancelled(cancel_event)
    if authorization_epoch is None:
        current = authorization_generation()
    else:
        assert_authorization_generation(authorization_epoch)
        current = authorization_epoch
    if current != generation:
        raise AuthorizationRevokedError("Pixiv 账号状态已变更，请重新加载")


def authorization_generation() -> int:
    with SEARCH_SESSION_LOCKS_GUARD:
        _observe_shared_authorization()
        return AUTHORIZATION_GENERATION


def _adopt_shared_logout(revision: str) -> bool:
    global LOCAL_LOGOUT_REVISION
    if revision == LOCAL_LOGOUT_REVISION:
        return False
    LOCAL_LOGOUT_REVISION = revision
    clear_authorized_state(force=True)
    ACCOUNTS.adopt_app_credentials(revoked=True)
    forget_local_session()
    ACCOUNT_AUTH.close()
    return True


def _adopt_shared_authorization() -> None:
    global LOCAL_WEB_SESSION_REVISION, LOCAL_APP_SESSION_REVISION
    logged_out = _adopt_shared_logout(SHARED_LOGOUT.read())
    web_revision = SHARED_WEB_SESSION.read()
    app_revision = SHARED_APP_SESSION.read()
    web_changed = web_revision != LOCAL_WEB_SESSION_REVISION
    app_changed = app_revision != LOCAL_APP_SESSION_REVISION
    if not logged_out and (web_changed or app_changed):
        clear_authorized_state(force=True)
    if web_changed:
        if web_revision.startswith("remembered:"):
            adopt_persistent_session()
        else:
            forget_local_session()
        LOCAL_WEB_SESSION_REVISION = web_revision
    if app_changed:
        ACCOUNTS.adopt_app_credentials(revoked=not app_revision.startswith("saved:"))
        LOCAL_APP_SESSION_REVISION = app_revision
    if AUTH_METHOD.reload():
        # Mode changes fence existing requests while preserving both credentials.
        clear_authorized_state(force=True)
        ACCOUNT_AUTH.close()


def _observe_shared_authorization() -> None:
    if (SHARED_LOGOUT.read() != LOCAL_LOGOUT_REVISION
            or SHARED_WEB_SESSION.read() != LOCAL_WEB_SESSION_REVISION
            or SHARED_APP_SESSION.read() != LOCAL_APP_SESSION_REVISION or AUTH_METHOD.changed()):
        with SHARED_LOGOUT.guard():
            _adopt_shared_authorization()


@contextmanager
def credential_publication():
    with SEARCH_SESSION_LOCKS_GUARD, SHARED_LOGOUT.guard():
        _adopt_shared_authorization()
        yield


def confirm_web_workspace(generation: int, owner: str) -> None:
    with credential_publication():
        if generation != AUTHORIZATION_GENERATION or AUTH_METHOD.get() != "web":
            raise AccountError("revoked", "账号已改变，请重新打开我的账号")
        cookie = web_session_cookie_header().get("Cookie", "")
        if not cookie:
            raise AccountError("reauth", "网页登录已失效，请重新登录")
        cookie_owner = re.match(r"PHPSESSID=(\d+)_", cookie)
        if cookie_owner and cookie_owner[1] != owner:
            invalidate_web_session(generation)
            raise AccountError("identity_mismatch", "官网当前登录的是另一个账号，请重新登录。")
        if cookie_owner is None:
            try:
                WORKSPACE_STORE.confirm_web_scope(account_scope(cookie), account_scope(owner))
            except TaskConflictError as error:
                raise AccountError("revoked", str(error)) from error
            except sqlite3.Error as error:
                raise AccountError("workspace_unavailable", "无法合并这个账号在本机的记录，请重试。") from error


@contextmanager
def app_login_publication():
    # The caller holds the shared credential mutex. An existing saved session
    # can be re-read if the replacement fails. A revoked vault stays hidden
    # until a new credential has actually been saved.
    revoked = SHARED_APP_SESSION.read().startswith("empty:")
    if not revoked:
        SHARED_APP_SESSION.advance(prefix="saved:")
    yield
    if revoked:
        SHARED_APP_SESSION.advance(prefix="saved:")


def assert_authorization_generation(expected: int | None) -> None:
    check_browsing_request()
    if expected is None:
        return
    with SEARCH_SESSION_LOCKS_GUARD:
        _observe_shared_authorization()
        if AUTHORIZATION_ACTIVE and AUTH_METHOD.get() == "app" and ACCOUNTS.account().snapshot()["needsAuthorization"]:
            clear_authorized_state(force=False)
        if not AUTHORIZATION_ACTIVE or AUTHORIZATION_GENERATION != expected:
            raise AuthorizationRevokedError("Pixiv 授权已撤销，请重新发起搜索")


@dataclass(frozen=True)
class ArtworkDetail:
    item: dict
    download_urls: tuple[dict[str, str], ...] = ()
    authorization_epoch: int | None = None
    browsing_generation: int = 0
    expires_at: float = 0.0
    publication: tuple[DetailPublication, int] | None = None

    def check_download(self) -> None:
        with SEARCH_SESSION_LOCKS_GUARD:
            pending = _observe_web_policy()
            if self.browsing_generation != BROWSING_GENERATION:
                raise AccountError("content_changed", "浏览设置已更新，请重新准备下载")
            if pending:
                raise AccountError("settings_pending", "浏览设置正在核对，请稍后下载。")
            assert_authorization_generation(self.authorization_epoch)
            self.check_visibility()

    def check_visibility(self) -> None:
        if self.publication is not None:
            owner, revision = self.publication
            owner.check_visible(revision)

    @contextmanager
    def deliver(self, check: Callable[[], None], cancel_event: threading.Event | None = None):
        with SEARCH_SESSION_LOCKS_GUARD:
            raise_if_search_cancelled(cancel_event)
            check()
            self.check_visibility()
            yield


ARTWORKS = ArtworkResources(SEARCH_SESSION_LOCKS_GUARD, assert_authorization_generation)


def read_pixiv_display_detail(
    artwork_id: str,
    *,
    allow_r18: bool,
    authorization_epoch: int | None = None,
    cancel_event: threading.Event | None = None,
    require_thumb: bool = False,
    network_timeout: float | None = None,
    refresh: bool = False,
) -> ArtworkDetail:
    raise_if_search_cancelled(cancel_event)
    detail = None if refresh else ARTWORKS.cached(artwork_id, authorization_epoch=authorization_epoch)
    cached = detail.item if detail is not None else None
    if cached is not None and ARTWORKS.current(
        cached, require_thumb=require_thumb,
    ):
        if cached.get("restriction") in RESTRICTED_CONTENT and not allow_r18:
            raise ArtworkRatingError("restricted artwork")
        assert_authorization_generation(detail.authorization_epoch)
        raise_if_search_cancelled(cancel_event)
        detail.check_visibility()
        return detail
    return _read_pixiv_detail(artwork_id, allow_r18, authorization_epoch=authorization_epoch,
                              cancel_event=cancel_event, network_timeout=network_timeout, refresh=refresh)


def read_pixiv_download_detail(
    artwork_id: str, *, allow_r18: bool, authorization_epoch: int | None,
    cancel_event: threading.Event | None, network_timeout: float = 90,
) -> ArtworkDetail:
    raise_if_search_cancelled(cancel_event)
    detail = ARTWORKS.cached(artwork_id, authorization_epoch=authorization_epoch)
    if detail is None or not detail.download_urls or detail.expires_at < time.monotonic():
        detail = _read_pixiv_detail(
            artwork_id, allow_r18, authorization_epoch=authorization_epoch,
            cancel_event=cancel_event, network_timeout=network_timeout,
        )
    if detail.item["restriction"] in RESTRICTED_CONTENT and not allow_r18:
        raise PixivPolicyError("restricted artwork")
    if detail.authorization_epoch is not None and detail.authorization_epoch != authorization_epoch:
        raise AuthorizationRevokedError("Pixiv 账号状态已更改，请重新准备下载")
    raise_if_search_cancelled(cancel_event)
    detail.check_download()
    return detail


def clear_authorized_state(*, force: bool = True) -> bool:
    global AUTHORIZATION_GENERATION, AUTHORIZATION_ACTIVE
    with SEARCH_SESSION_LOCKS_GUARD:
        if not force and not AUTHORIZATION_ACTIVE:
            return False
        AUTHORIZATION_ACTIVE = False
        AUTHORIZATION_GENERATION += 1
        UGOIRA_RESOURCES.clear()
        DETAIL_RESOURCES.clear()
        ARTISTS.clear()
        APP_GALLERY.clear()
        POPULARITY.invalidate()
        ACCOUNTS.invalidate()
        ARTWORKS.clear(account_only=True)
        SEARCH.revoke()
    return True


def stop_pending_work() -> None:
    """Fence process-owned requests before closing their executors/transports."""
    with SEARCH_SESSION_LOCKS_GUARD:
        if BACKEND_STOP.is_set():
            return
        BACKEND_STOP.set()
        cancel_all_search_requests()
        clear_authorized_state(force=True)


def _clear_shared_web_session() -> None:
    global LOCAL_WEB_SESSION_REVISION
    # Revocation survives a failure or interruption during the vault update.
    try:
        LOCAL_WEB_SESSION_REVISION = SHARED_WEB_SESSION.advance(prefix="empty:")
    finally:
        forget_local_session()


def invalidate_web_session(generation: int) -> None:
    """Retire only the Web session whose own request proved it has expired."""
    with credential_publication():
        if generation != AUTHORIZATION_GENERATION or AUTH_METHOD.get() != "web":
            return
        try:
            _clear_shared_web_session()
            delete_session()
        finally:
            clear_authorized_state(force=True)


def disconnect_authorized_session(expected_generation: int) -> None:
    # Login, logout, and authorization snapshots share one linearization lock.
    # Otherwise a concurrent login can land between credential deletion and
    # cache revocation, leaving a new credential that silently reactivates after
    # logout has already reported success.
    global LOCAL_LOGOUT_REVISION, LOCAL_APP_SESSION_REVISION
    with credential_publication():
        if expected_generation != AUTHORIZATION_GENERATION:
            raise AuthorizationRevokedError("登录状态已更改，请确认当前账号。")
        try:
            _clear_shared_web_session()
            LOCAL_APP_SESSION_REVISION = SHARED_APP_SESSION.advance(prefix="empty:")
            ACCOUNTS.adopt_app_credentials(revoked=True)
            LOCAL_LOGOUT_REVISION = SHARED_LOGOUT.advance()
            ACCOUNT_AUTH.close()
            try:
                ACCOUNTS.disconnect()
            finally:
                delete_session()
        finally:
            # In-memory authorization and restricted capabilities are revoked
            # even when Credential Manager cannot durably remove the credential.
            clear_authorized_state(force=True)


def verify_web_identity(clean_value, cancel_event):
    ensure_network_opener_current()
    raw, _ = pixiv_request("https://www.pixiv.net/", session_value=clean_value,
                           max_bytes=8 * 1024 * 1024, timeout=10, attempts=1, cancel_event=cancel_event)
    parser = HomepageIdentity()
    parser.feed(raw.decode("utf-8"))
    owner = parser.user_id()
    cookie_owner = re.match(r"(\d+)_", clean_value)
    if cookie_owner and cookie_owner[1] != owner:
        raise AccountError("identity_mismatch", "网页登录的账号与登录信息不符，请重新登录。")
    return owner


def connect_authorized_session(value: str, *, remember: bool, expected_generation: int | None = None,
                               cancel_event: threading.Event | None = None) -> int:
    # Verify the candidate without replacing the current account or holding the
    # credential lock during network I/O. Recheck its generation at publication.
    clean_value = validate_session_value(value)
    generation = authorization_generation() if expected_generation is None else expected_generation
    with SEARCH_SESSION_LOCKS_GUARD:
        if generation != AUTHORIZATION_GENERATION or AUTH_METHOD.get() != "web":
            raise AccountError("revoked", "账户状态已变化，请重新打开登录窗口")
    with authentication_recovery(REQUEST_COORDINATOR):
        owner = verify_web_identity(clean_value, cancel_event)
    global LOCAL_WEB_SESSION_REVISION
    with credential_publication(), search_request_publication():
        raise_if_search_cancelled(cancel_event)
        if BACKEND_STOP.is_set():
            raise AuthorizationRevokedError("应用正在退出，请重新打开")
        if generation != AUTHORIZATION_GENERATION or AUTH_METHOD.get() != "web":
            raise AccountError("revoked", "账户状态已变化，请重新打开登录窗口")
        try:
            _clear_shared_web_session()
        finally:
            clear_authorized_state(force=True)
        try:
            if remember:
                delete_session()
            store_session(clean_value, remember=remember)
            if remember:
                LOCAL_WEB_SESSION_REVISION = SHARED_WEB_SESSION.advance(prefix="remembered:")
            ACCOUNTS.remember_web_owner(AUTHORIZATION_GENERATION, owner)
        except (OSError, sqlite3.Error) as error:
            invalidate_web_session(AUTHORIZATION_GENERATION)
            raise AccountError("credential_storage", "登录状态未能保存，请检查本机存储后重试") from error
        except AccountError:
            invalidate_web_session(AUTHORIZATION_GENERATION)
            raise
        mark_authorized_session()
        REQUEST_COORDINATOR.session_connected()
        return AUTHORIZATION_GENERATION


def mark_authorized_session() -> None:
    """Record a Web session after its candidate identity has been verified."""
    global AUTHORIZATION_ACTIVE
    with SEARCH_SESSION_LOCKS_GUARD:
        AUTHORIZATION_ACTIVE = True


def _local_session() -> tuple[bool, str]:
    """Observe credentials while the caller holds SEARCH_SESSION_LOCKS_GUARD."""
    if BACKEND_STOP.is_set():
        return False, AUTH_METHOD.get()
    _observe_shared_authorization()
    method = AUTH_METHOD.get()
    if method == "app":
        app = ACCOUNTS.account().snapshot()
        present = app["connected"] and not app["needsAuthorization"]
    else:
        present = bool(web_session_cookie_header())
    if not present:
        clear_authorized_state(force=False)
    return present, method


def validated_authorization(force: bool = False) -> tuple[bool, int | None]:
    """Atomically validate the local session and capture its revocation epoch."""
    global AUTHORIZATION_ACTIVE
    with SEARCH_SESSION_LOCKS_GUARD:
        present, method = _local_session()
        if not present:
            return False, None
        if method == "web":
            _observe_web_policy()
        AUTHORIZATION_ACTIVE = True
        return True, AUTHORIZATION_GENERATION


def read_authorization_snapshot() -> tuple[bool, int | None, int]:
    with SEARCH_SESSION_LOCKS_GUARD:
        connected, epoch = validated_authorization()
        return connected, epoch, AUTHORIZATION_GENERATION


READ_SCOPES = ReadScopes(
    track=tracked_search_request,
    capture_identity=lambda: read_authorization_snapshot(),
    check_current=lambda event, generation, epoch: assert_read_current(event, generation, epoch),
)


def web_search_scope(uid):
    # A replacement Web login, even for the same UID, needs its own opt-in.
    return account_scope(f"{uid}:{LOCAL_WEB_SESSION_REVISION}")


def web_search_enabled():
    if not AUTH_METHOD.web_search_scope or AUTH_METHOD.get() != "app":
        return False
    return AUTH_METHOD.web_search_scope == web_search_scope(ACCOUNTS.account().snapshot()["uid"]) and bool(read_session())


def verified_search_session(generation, cancel_event=None, *, refresh=False):
    with SEARCH_SESSION_LOCKS_GUARD:
        assert_authorization_generation(generation)
        if AUTH_METHOD.get() != "app":
            raise AccountError("method", "网页登录已直接使用网页检索")
        uid = ACCOUNTS.account().snapshot()["uid"]
        value = read_session()
    if not value:
        raise AccountError("reauth", "请先在「我的账号」中用同一账号登录网页版，再切回「App 授权」。")
    owner = ACCOUNTS.search_web_owner(generation, lambda: verify_web_identity(value, cancel_event), refresh=refresh)
    if not uid or owner != uid:
        raise AccountError("identity_mismatch", "网页版和 App 登录的账号不同。请在「我的账号」中用同一账号重新登录网页版。")
    return uid, value


def auth_status_snapshot() -> dict:
    global AUTHORIZATION_ACTIVE
    with SEARCH_SESSION_LOCKS_GUARD:
        session_present, method = _local_session()
        policy_status = "ready"
        if session_present and method == "web":
            try:
                if _observe_web_policy():
                    policy_status = "pending"
            except AccountError as error:
                if error.kind != "settings_unavailable":
                    raise
                policy_status = "unavailable"
        if session_present and policy_status != "unavailable":
            AUTHORIZATION_ACTIVE = True
        scope, prior_scope = workspace_ownership() if not BACKEND_STOP.is_set() else ("public", None)
        identity_confirmed = method != "web" or ACCOUNTS.cached_web_owner(AUTHORIZATION_GENERATION) is not None
        return {
            "loggedIn": session_present,
            "sessionPresent": session_present,
            "authState": ("authorized" if identity_confirmed else "unconfirmed") if session_present else "unauthenticated",
            "authorizationGeneration": AUTHORIZATION_GENERATION,
            "authMethod": method,
            "webSearchEnabled": session_present and web_search_enabled(),
            "webSearchRevision": AUTH_METHOD.web_search_revision,
            "authMethodNeedsRepair": AUTH_METHOD.needs_repair,
            "workspaceScope": scope,
            "workspacePriorScope": prior_scope,
            "browsingGeneration": BROWSING_GENERATION,
            "browsingPolicyStatus": policy_status,
        }


class NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        reject_pixiv_redirect(req.full_url, req.get_header("Cookie", ""), headers)


PIXIV_OPENER = PooledOpener(StrictLoopbackProxyHandler({}), NoRedirectHandler(),
                           maximum=PIXIV_HTTP_CLIENTS, per_origin=PIXIV_HTTP_CLIENTS)
PIXIV_PROXY = ""
PIXIV_NETWORK_FINGERPRINT: tuple[str] | None = None
PIXIV_NETWORK_CHECKED_AT = 0.0
PIXIV_NETWORK_LOCK = threading.Lock()
NETWORK_RECHECK_SECONDS = 1.0


def _view_date_proof(generation, author, stamp):
    return hmac.digest(_VIEW_DATE_SECRET, f"{generation}/{author}/{stamp}".encode(), "sha256").hex()


def _author_page_for_display(result, generation):
    # Sign copies at delivery. Cached items are shared by windows and sessions.
    items = []
    for item in result["items"]:
        if item.get("sortDate"):
            stamp = datetime.fromisoformat(item["sortDate"]).astimezone(timezone.utc).isoformat(timespec="seconds")
            item = {**item, "viewProof": _view_date_proof(generation, item["userId"], stamp)}
        items.append(item)
    return {**result, "items": items}


def configured_loopback_proxy() -> str:
    state = windows_proxy_state()
    proxy = normalize_loopback_proxy(os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or "")
    if not proxy and state.get("proxyEnabled"):
        proxy = normalize_loopback_proxy(state.get("proxyServer", ""))
    return proxy


def _update_network_opener(*, max_age: float) -> str:
    global PIXIV_OPENER, PIXIV_PROXY, PIXIV_NETWORK_FINGERPRINT, PIXIV_NETWORK_CHECKED_AT
    with PIXIV_NETWORK_LOCK:
        now = time.monotonic()
        if (
            PIXIV_NETWORK_FINGERPRINT is not None
            and max_age > 0
            and now - PIXIV_NETWORK_CHECKED_AT < max_age
        ):
            return PIXIV_PROXY
        proxy = configured_loopback_proxy()
        fingerprint = (proxy,)
        if fingerprint == PIXIV_NETWORK_FINGERPRINT:
            PIXIV_NETWORK_CHECKED_AT = now
            return PIXIV_PROXY
        # A failed replacement may not mark the old route as freshly checked.
        PIXIV_NETWORK_CHECKED_AT = float("-inf")
        configuration = (PIXIV_OPENER.configuration if isinstance(PIXIV_OPENER, BrowserTransport)
                         else load_browser_profile(LIBRARY / "browser-profile.json"))
        configuration = replace(configuration, language=LOGIN_CONTEXT.accept_language)
        opener = BrowserTransport(proxy, profile=configuration)
        HTTP_LOG.info("Pixiv browser transport profile=%s revision=%s", opener.profile, configuration.revision)
        previous = PIXIV_OPENER
        PIXIV_OPENER = opener
        PIXIV_PROXY = proxy
        PIXIV_NETWORK_FINGERPRINT = fingerprint
        PIXIV_NETWORK_CHECKED_AT = time.monotonic()
        previous.close()
        return proxy


def refresh_network_opener() -> str:
    return _update_network_opener(max_age=0.0)


def ensure_network_opener_current() -> str:
    return _update_network_opener(max_age=NETWORK_RECHECK_SECONDS)


def _read_cancellable_response(
    response,
    *,
    max_bytes: int,
    cancel_event: threading.Event,
    deadline: float,
    output: BinaryIO | None = None,
    on_chunk: Callable[[int], None] | None = None,
) -> bytes | int:
    """Read a response while a small watcher can close a blocked socket."""
    watcher_done = threading.Event()
    deadline_reached = threading.Event()

    def interrupt_response() -> None:
        # Buffered HTTP readers can hold their own lock while blocked in recv().
        # Shutting down the underlying CPython socket wakes that read first.
        raw = getattr(getattr(response, "fp", None), "raw", None)
        stream_socket = getattr(raw, "_sock", None)
        if stream_socket is not None:
            try:
                stream_socket.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        try:
            response.close()
        except OSError:
            pass

    def interrupt_blocked_read() -> None:
        while not watcher_done.wait(0.05):
            if cancel_event.is_set():
                interrupt_response()
                return
            if time.monotonic() >= deadline:
                deadline_reached.set()
                interrupt_response()
                return

    watcher = threading.Thread(target=interrupt_blocked_read, daemon=True)
    watcher.start()
    chunks: list[bytes] = []
    received = 0
    try:
        while received <= max_bytes:
            raise_if_search_cancelled(cancel_event)
            if deadline_reached.is_set() or time.monotonic() >= deadline:
                raise TimeoutError("Pixiv response deadline exceeded")
            try:
                chunk = response.read(min(64 * 1024, max_bytes + 1 - received))
            except Exception:
                if cancel_event.is_set():
                    raise SearchCancelledError("搜索已取消") from None
                if deadline_reached.is_set() or time.monotonic() >= deadline:
                    raise TimeoutError("Pixiv response deadline exceeded") from None
                raise
            if not chunk:
                break
            if output is None:
                chunks.append(chunk)
            else:
                output.write(chunk)
            received += len(chunk)
            if on_chunk is not None:
                on_chunk(len(chunk))
        raise_if_search_cancelled(cancel_event)
        if deadline_reached.is_set() or time.monotonic() >= deadline:
            raise TimeoutError("Pixiv response deadline exceeded")
        return b"".join(chunks) if output is None else received
    finally:
        watcher_done.set()
        watcher.join(timeout=0.2)


def pixiv_request(
    url: str, image_only: bool = False, max_bytes: int = MAX_REMOTE_BYTES,
    session_value: str = "", *, anonymous: bool = False, timeout: float = 25,
    attempts: int = 2, cancel_event: threading.Event | None = None,
    output: BinaryIO | None = None, max_duration: float | None = None,
    download: bool = False,
    archive: bool = False, queue_deadline: float | None = None,
) -> tuple[bytes, str]:
    """Read small responses in memory, or stream to a seekable caller-owned file."""
    if not is_allowed_pixiv_url(url, image_only=image_only):
        raise PixivPolicyError("不允许的 Pixiv 地址")
    request_headers = dict(PIXIV_HEADERS)
    check_context = ACCOUNT_REQUEST_CHECK.get()
    with SEARCH_SESSION_LOCKS_GUARD:
        if session_value:
            if image_only: raise PixivPolicyError("账户会话不得发送到图片CDN")
            request_headers["Cookie"] = f"PHPSESSID={session_value}"
        elif not image_only and not anonymous:
            request_headers.update(session_cookie_header())
        epoch = AUTHORIZATION_GENERATION

    def check_request():
        check_context()
        raise_if_search_cancelled(cancel_event)
        if "Cookie" in request_headers and authorization_generation() != epoch:
            raise AuthorizationRevokedError("Pixiv 账号状态已更改，请重新发起请求")

    def check_queue():
        check_request()
        if queue_deadline is not None and time.monotonic() >= queue_deadline:
            raise RequestDeferredError("request_queue", 2)

    if "Cookie" in request_headers and not session_value and urllib.parse.urlsplit(url).path != "/":
        check_request()
        ACCOUNTS.web_owner(epoch)
        check_request()

    def block_response(kind):
        with SEARCH_SESSION_LOCKS_GUARD:
            check_request()
            if kind == "authentication_required" and "Cookie" in request_headers:
                if session_value:
                    return AccountError("reauth", "网页登录已失效，请在「我的账号」中重新登录。")
                invalidate_web_session(epoch)
            return REQUEST_COORDINATOR.block(kind)

    last_error = None
    priority = REQUEST_PRIORITY.get()
    request_path = urllib.parse.urlsplit(url).path
    activity = "detail" if request_path.startswith("/ajax/illust/") else "browse" if image_only else "search"
    attempt_count = max(1, min(int(attempts), 2))
    request_timeout = max(1.0, min(float(timeout), 90.0))
    for attempt in range(attempt_count):
        raise_if_search_cancelled(cancel_event)
        request = urllib.request.Request(url, headers=request_headers)
        request._moku_check = check_request
        sample = None
        succeeded = False
        track_download = download and image_only and priority == 1

        def pace():
            REQUEST_COORDINATOR.before_send(image_only, check_queue, priority=priority, activity=activity)

        def start_sample():
            nonlocal sample
            if track_download:
                sample = REQUEST_COORDINATOR.start_download_sample(opener, archive=archive)

        def before_send():
            pace()
            start_sample()

        def received_chunk(size):
            if sample is not None:
                sample.received(size)

        request._moku_before_send = before_send
        request._moku_phase = "open"
        request._moku_reused = False
        opener, proxy = None, ""
        started = time.monotonic()
        try:
            with REQUEST_COORDINATOR.slot(image_only, check_queue, download=download, archive=archive, priority=priority):
                with PIXIV_NETWORK_LOCK:
                    opener, proxy = PIXIV_OPENER, PIXIV_PROXY
                duration = max_duration if max_duration is not None else request_timeout
                if output is not None:
                    output.seek(0)
                    output.truncate()
                if isinstance(opener, BrowserTransport):
                    pace()
                    check_queue()
                    ensure_network_opener_current()
                    request._moku_phase = "browser_transfer"
                    with ExitStack() as route:
                        # Select and pin together, after all pacing waits.
                        with PIXIV_NETWORK_LOCK:
                            opener, proxy = PIXIV_OPENER, PIXIV_PROXY
                            perform = route.enter_context(opener.reserve())
                        raw, content_type = opener.fetch(
                            url, request_headers, output=output, maximum=max_bytes,
                            timeout=request_timeout, deadline=time.monotonic() + duration, check=check_request,
                            before_send=start_sample, perform=perform,
                            **({"on_chunk": received_chunk} if track_download else {}),
                        )
                    if content_type == "text/html":
                        detect_pixiv_verification_response(raw, output)
                    REQUEST_COORDINATOR.success()
                    succeeded = True
                    return raw, content_type
                deadline = request._moku_deadline = time.monotonic() + duration
                with opener.open(request, timeout=request_timeout) as response:
                    final_url = response.geturl()
                    if not is_allowed_pixiv_url(final_url, image_only=image_only):
                        raise PixivPolicyError("Pixiv 重定向到了不允许的地址")
                    if response.status == 206 or response.headers.get("Content-Range"):
                        raise PixivPolicyError("Pixiv 返回了局部内容，请重新下载完整文件")
                    content_type = response.headers.get_content_type()
                    length = response.headers.get("Content-Length")
                    declared_length = None
                    if length:
                        try:
                            declared_length = int(length)
                        except (TypeError, ValueError) as exc:
                            raise PixivPolicyError("Pixiv 返回了无效的 Content-Length") from exc
                        if declared_length < 0 or declared_length > max_bytes:
                            raise PixivPolicyError("远程响应过大")
                    request._moku_phase = "response_body"
                    raw = _read_cancellable_response(
                        response,
                        max_bytes=max_bytes,
                        cancel_event=cancel_event or threading.Event(),
                        deadline=deadline,
                        **({"output": output} if output is not None else {}),
                        **({"on_chunk": received_chunk} if track_download else {}),
                    )
                    received = len(raw) if output is None else raw
                    if received > max_bytes:
                        raise PixivPolicyError("远程响应过大")
                    if declared_length is not None and received != declared_length:
                        raise http.client.IncompleteRead(raw if output is None else b"", declared_length - received)
                    if content_type == "text/html":
                        detect_pixiv_verification_response(raw, output)
                    REQUEST_COORDINATOR.success()
                    succeeded = True
                    return raw if output is None else b"", content_type
        except RequestBlockedError as exc:
            if exc.upstream:
                raise block_response(exc.kind) from exc
            raise
        except (OSError, http.client.HTTPException) as exc:
            if isinstance(exc, urllib.error.HTTPError):
                exc.close()
                if exc.code == 429:
                    raise REQUEST_COORDINATOR.limit(exc.headers.get("Retry-After")) from exc
                if exc.headers.get("cf-mitigated") == "challenge":
                    raise block_response("verification_required") from exc
                if exc.code == 401:
                    if image_only:
                        raise RequestBlockedError("access_denied") from exc
                    raise block_response("authentication_required") from exc
                if exc.code == 403:
                    raise RequestBlockedError("access_denied") from exc
                if exc.code in {404, 410}:
                    raise RequestBlockedError("not_found") from exc
            raise_if_search_cancelled(cancel_event)
            failure = classify_network_error(exc)
            retryable = should_retry_status(exc.code) if isinstance(exc, urllib.error.HTTPError) else failure.retryable
            if retryable:
                REQUEST_COORDINATOR.failure()
            retry = retryable and attempt < attempt_count - 1
            HTTP_LOG.warning(
                "Pixiv request failed host=%s route=%s phase=%s attempt=%d/%d kind=%s code=%s ms=%d reused=%s retry=%s profile=%s",
                urllib.parse.urlsplit(url).hostname, proxy or "direct-or-tun", request._moku_phase,
                attempt + 1, attempt_count, failure.kind, failure.code,
                round((time.monotonic() - started) * 1000),
                "unavailable" if isinstance(opener, BrowserTransport) else request._moku_reused, retry,
                getattr(opener, "profile", "compatibility"),
            )
            if not retry:
                raise
            last_error = exc
        finally:
            REQUEST_COORDINATOR.finish_download_sample(sample, succeeded)
        delay = .6 * (2 ** attempt) + random.uniform(0, .4)
        if cancel_event is None:
            time.sleep(delay)
        elif cancel_event.wait(delay):
            raise SearchCancelledError("搜索已取消")
    raise last_error or PixivPolicyError("Pixiv 连接失败")


def detect_pixiv_verification(raw: bytes) -> None:
    prefix = raw[:16384].lower()
    if b"/cdn-cgi/challenge-platform/" in prefix or b"cf-chl-" in prefix:
        raise RequestBlockedError("verification_required", upstream=True)


def detect_pixiv_verification_response(raw: bytes, output: BinaryIO | None) -> None:
    if output is not None:
        position = output.tell()
        output.seek(0)
        raw = output.read(16384)
        output.seek(position)
    detect_pixiv_verification(raw)


def pixiv_json(
    url: str, *, timeout: float = 25, attempts: int = 2,
    cancel_event: threading.Event | None = None, session_value: str = "",
) -> dict:
    request_options = {
        "max_bytes": 8 * 1024 * 1024,
        "timeout": timeout,
        "attempts": attempts,
    }
    if cancel_event is not None:
        request_options["cancel_event"] = cancel_event
    if session_value:
        request_options["session_value"] = session_value
    raw, content_type = pixiv_request(url, **request_options)
    if content_type != "application/json":
        raise PixivPolicyError("Pixiv 返回了非 JSON 数据")
    try:
        data = json.loads(raw)
    except (TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise PixivPolicyError("Pixiv 返回的数据无法解析") from exc
    if not isinstance(data, dict):
        raise PixivPolicyError("Pixiv 返回的数据格式异常")
    if data.get("error"):
        error = data["error"]
        message = error.get("message") if isinstance(error, dict) else data.get("message")
        if message == "Rate Limit":
            raise REQUEST_COORDINATOR.limit(None)
        raise PixivPolicyError("Pixiv API 拒绝了当前请求")
    return data


def search_pixiv_json(url: str, cancel_event: threading.Event | None, *, session_value: str = "") -> dict:
    raise_if_search_cancelled(cancel_event)
    while not SEARCH_NETWORK_SLOTS.acquire(timeout=SEARCH_NETWORK_POLL_SECONDS):
        raise_if_search_cancelled(cancel_event)
    options = {}
    if cancel_event is not None:
        options = {
            "timeout": SEARCH_REMOTE_TIMEOUT_SECONDS,
            "attempts": 2,
            "cancel_event": cancel_event,
        }
    if session_value:
        options["session_value"] = session_value
    try:
        raise_if_search_cancelled(cancel_event)
        future = SEARCH_NETWORK_POOL.submit(copy_context().run, pixiv_json, url, **options)
    except BaseException:
        SEARCH_NETWORK_SLOTS.release()
        raise
    future.add_done_callback(lambda _future: SEARCH_NETWORK_SLOTS.release())
    if cancel_event is None:
        return future.result()
    while True:
        if cancel_event.is_set():
            future.cancel()
            raise SearchCancelledError("搜索已取消")
        try:
            data = future.result(timeout=SEARCH_NETWORK_POLL_SECONDS)
            break
        except FutureTimeoutError:
            # concurrent.futures.TimeoutError aliases built-in TimeoutError on
            # current Python versions. A completed future therefore means the
            # poll raced with completion. Re-read the completed future so a
            # successful result is preserved and a worker exception propagates.
            if future.done():
                try:
                    data = future.result()
                except Exception:
                    raise_if_search_cancelled(cancel_event)
                    raise
                break
        except Exception:
            raise_if_search_cancelled(cancel_event)
            raise
    raise_if_search_cancelled(cancel_event)
    return data


def windows_proxy_state() -> dict:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled = int(winreg.QueryValueEx(key, "ProxyEnable")[0]) == 1
            try: stored_server = str(winreg.QueryValueEx(key, "ProxyServer")[0])
            except FileNotFoundError: stored_server = ""
            server = stored_server
            try: pac = str(winreg.QueryValueEx(key, "AutoConfigURL")[0])
            except FileNotFoundError: pac = ""
    except OSError:
        enabled, server, stored_server, pac = False, "", "", ""
    env_proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or ""
    mode = "manual-env" if env_proxy else ("system-proxy" if enabled else "direct-or-tun")
    return {"mode": mode, "proxyEnabled": enabled, "proxyServer": server if enabled else "", "proxyStored": stored_server, "pac": pac if enabled else "", "environmentProxy": bool(env_proxy)}


NETWORK_DIAGNOSTIC_TARGETS = (
    ("pixiv", "https://www.pixiv.net/", False),
    ("cdn", "https://i.pximg.net/img-original/img/2021/10/02/18/47/29/93172108_p1.jpg", True),
)


def _run_network_diagnostic_check(target: tuple[str, str, bool]) -> dict:
    name, url, image_only = target
    started = time.monotonic()
    try:
        raw, content_type = pixiv_request(
            url, image_only=image_only, max_bytes=1024 * 1024,
            anonymous=True, timeout=7, attempts=1, queue_deadline=started + 5,
        )
        return {
            "name": name, "ok": True, "contentType": content_type,
            "bytes": len(raw), "ms": round((time.monotonic() - started) * 1000),
        }
    except RequestDeferredError as exc:
        return {
            "name": name, "ok": False, "errorKind": "waiting", "errorCode": exc.kind,
            "message": str(exc), "retryAfterSeconds": exc.retry_after,
            "ms": round((time.monotonic() - started) * 1000),
        }
    except RequestBlockedError as exc:
        return {
            "name": name, "ok": False, "errorKind": "paused", "errorCode": exc.kind,
            "message": str(exc), "ms": round((time.monotonic() - started) * 1000),
        }
    except Exception as exc:
        failure = classify_network_error(exc)
        return {
            "name": name, "ok": False, "errorKind": failure.kind, "errorCode": failure.code,
            "ms": round((time.monotonic() - started) * 1000),
        }


def run_network_diagnostic_checks() -> list[dict]:
    with ThreadPoolExecutor(max_workers=len(NETWORK_DIAGNOSTIC_TARGETS), thread_name_prefix="moku-net-check") as pool:
        return list(pool.map(_run_network_diagnostic_check, NETWORK_DIAGNOSTIC_TARGETS))


def public_network_state(state: dict, *, selected_proxy: str = "") -> dict:
    """Expose route capability without leaking local proxy addresses or PAC URLs."""
    return {
        "mode": str(state.get("mode") or "direct-or-tun"),
        "proxyEnabled": bool(state.get("proxyEnabled")),
        "environmentProxy": bool(state.get("environmentProxy")),
        "proxySelected": bool(selected_proxy),
        "pacConfigured": bool(state.get("pac")),
    }


def human_network_summary(state: dict, selected_proxy: str, checks: list[dict]) -> dict:
    mode = str(state.get("mode") or "direct-or-tun")
    if selected_proxy:
        route = "Windows 系统代理" if mode == "system-proxy" else "MOKU 环境代理"
    elif state.get("proxyEnabled"):
        route = "系统代理配置不可用"
    else:
        route = "直连 / TUN"
    results = {str(row.get("name")): bool(row.get("ok")) for row in checks}
    failures = {row.get("errorKind") for row in checks if not row.get("ok")}
    pixiv_ok = results.get("pixiv", False)
    cdn_ok = results.get("cdn", False)
    if "paused" in failures:
        headline = "请求已暂停，网络检测暂缓"
        guidance = "请在 Pixiv 官方页面完成登录或验证，再点击继续请求后检测。"
    elif "waiting" in failures:
        seconds = max(row.get("retryAfterSeconds", 0) for row in checks)
        headline = "请求过于频繁，请稍后再检测网络。" if any(row.get("errorCode") == "upstream_rate_limit" for row in checks) else "请求正在排队，网络检测暂缓"
        guidance = f"请在 {seconds} 秒后重新检测。"
    elif pixiv_ok and cdn_ok:
        headline = "当前网络可以使用 Pixiv"
        guidance = "Pixiv 主站和图片线路均已匿名测试通过。"
    elif pixiv_ok:
        headline = "Pixiv 主站可用，但图片线路异常"
        guidance = "搜索可能可用，但缩略图和下载可能失败；请检查代理是否同时代理 i.pximg.net。"
    elif state.get("proxyEnabled") and not selected_proxy:
        headline = "系统代理已开启，但 MOKU 无法使用该配置"
        guidance = "MOKU 只接受本机 HTTP 代理入口；请确认代理地址是 127.0.0.1 或 localhost，且端口正在运行。"
    elif "certificate" in failures:
        headline = "Pixiv 连接的证书校验失败"
        guidance = "请检查系统日期和时间，以及本机代理是否使用已受信任的证书。"
    elif "tls_protocol" in failures:
        headline = "TLS 协议或本地代理入口异常"
        guidance = "请核对本机 HTTP 代理的协议和端口，例如 http://127.0.0.1:7890。"
    elif "dns" in failures:
        headline = "Pixiv 域名解析失败"
        guidance = "请检查当前网络或代理的 DNS 配置，再重新检测。"
    elif selected_proxy and failures.intersection({"tls", "reset", "proxy"}):
        headline = "当前代理到 Pixiv 的连接异常"
        guidance = "请检查当前节点到 Pixiv 主站和图片 CDN 的链路，更换可用节点后重新检测。"
    else:
        headline = "当前网络无法连接 Pixiv"
        guidance = "请开启可用的 Windows 系统代理或 TUN 全局模式，再重新检测。"
    return {"routeLabel": route, "headline": headline, "guidance": guidance}


SEARCH = SearchSessions(
    SEARCH_SESSION_LOCKS_GUARD, check_authorization=assert_authorization_generation,
    check_cancelled=raise_if_search_cancelled, authorize_images=ARTWORKS.authorize_works,
    prune_images=ARTWORKS.prune_search,
)


ARTISTS = ArtistService(search_pixiv_json)
ACCOUNTS = AccountPages(directory=LIBRARY,
    cache_path=session_revision_path().with_name("account-cache.sqlite3"), request_json=pixiv_json,
    request_homepage=lambda: pixiv_request("https://www.pixiv.net/", max_bytes=8*1024*1024)[0].decode("utf-8"),
    generation=authorization_generation, coordinator=REQUEST_COORDINATOR, proxy=ensure_network_opener_current,method=AUTH_METHOD.get,
    commit_guard=SEARCH_SESSION_LOCKS_GUARD, stopped=lambda:BACKEND_STOP.is_set(),
    credential_publication=credential_publication, login_publication=app_login_publication,
    confirm_web_owner=confirm_web_workspace, invalidate_web_session=invalidate_web_session)
ACCOUNT_AUTH = AccountAuthorization(ACCOUNTS)
CLOUD_STATE = CloudState(LIBRARY / "cloud-state.sqlite3")


def cloud_web_context(generation):
    assert_authorization_generation(generation)
    if AUTH_METHOD.get() != "web":
        raise AccountError("method", "当前未选择网页登录")
    headers = dict(PIXIV_HEADERS)
    headers.update(web_session_cookie_header())
    if not headers.get("Cookie"):
        raise AccountError("reauth", "请先完成网页登录")
    ensure_network_opener_current()
    with PIXIV_NETWORK_LOCK:
        return headers, PIXIV_PROXY, lambda: assert_authorization_generation(generation), getattr(PIXIV_OPENER, "profile", "chrome152")


CLOUD_WEB = WebCloudTransport(REQUEST_COORDINATOR, cloud_web_context)
CLOUD = CloudActions(ACCOUNTS, CLOUD_STATE, CLOUD_WEB.post, SEARCH_SESSION_LOCKS_GUARD)
DISCOVERY = DiscoveryService(pages=ACCOUNTS, context=CLOUD.context,
    follow_states=lambda owner,method,authors:CLOUD_STATE.many(owner,method,[],authors)["follow"])


def check_app_request(generation, cancel_event=None):
    raise_if_search_cancelled(cancel_event)
    assert_authorization_generation(generation)


APP_GALLERY=AppGallery(lambda path,check:ACCOUNTS.account().request("GET",path,check=check),check_app_request)

def popularity_bookmark_metadata(identifier, mode, generation):
    ACCOUNTS.check(generation)
    audience = {}
    if AUTH_METHOD.get()=="app":
        raw=ACCOUNTS.account().request("GET","/v1/illust/detail?"+urllib.parse.urlencode({"illust_id":identifier,"filter":"for_android"}),
            check=lambda:ACCOUNTS.check(generation))
        body = raw.get("illust")
        if not isinstance(body, dict) or str(body.get("id")) != identifier:
            raise AccountError("invalid_data", "收藏数摘要的作品身份不符")
        restriction = validate_app_artwork(body, allow_r18=mode != "safe")
        count = app_number(body, "total_bookmarks", optional=True)
    else:
        body = source_body(pixiv_json(f"https://www.pixiv.net/ajax/illust/{identifier}?lang=zh"))
        if web_detail_id(body) != identifier:
            raise AccountError("invalid_data", "收藏数摘要的作品身份不符")
        restriction = validate_web_artwork(body, allow_r18=mode != "safe", detail=True, logged_in=True)
        count = bookmark_count(body)
        audience["loginOnly"] = body["isLoginOnly"]
    if not matches_content_mode(restriction, mode):
        raise ArtworkRatingError("作品分级已变化，请刷新当前列表")
    ACCOUNTS.check(generation)
    return {"bookmarks": count, **audience}

def popularity_search_metadata(job, generation, cancel_event):
    ACCOUNTS.check(generation)
    source = job.get("sourceGeneration", "legacy" if job["items"] or job["sourcePage"] > 1 else "")
    result = search_pixiv_results(
        job["query"], job["mode"], job["sourcePage"], job["workType"], job["includeAi"],
        authorized=True, authorization_epoch=generation, cancel_event=cancel_event,
        fuzzy=job["fuzzy"], start_date=job["startDate"], end_date=job["endDate"],
        snapshot_id=job["index"], authorize_images=False, sort_source_generation=source,
    )
    ACCOUNTS.check(generation)
    return result


POPULARITY=PopularityService(pages=ACCOUNTS, context=CLOUD.context, discovery=DISCOVERY,
    app_get=lambda path,generation:ACCOUNTS.account().request("GET",path,check=lambda:ACCOUNTS.check(generation)),
    web_get=lambda url:search_pixiv_json(url,None),
    detail=popularity_bookmark_metadata, search_get=popularity_search_metadata)


def _invalidate_browsing_state():
    global BROWSING_GENERATION
    BROWSING_GENERATION += 1
    UGOIRA_RESOURCES.clear()
    DETAIL_RESOURCES.clear()
    DOWNLOAD_AHEAD.clear()
    ACCOUNTS.invalidate_display_views()
    POPULARITY.invalidate()
    DISCOVERY.invalidate()
    reset_search_caches()
    ARTWORKS.clear()


def _observe_web_policy(owner=None):
    """Adopt committed policy for the active Web session without a network read."""
    global OBSERVED_WEB_POLICY
    if BACKEND_STOP.is_set() or (owner is None and AUTH_METHOD.get() != "web"):
        return False
    if owner is None:
        cookie = web_session_cookie_header().get("Cookie", "")
        if not cookie:
            return False
        match = re.match(r"PHPSESSID=([0-9]{1,30})_", cookie)
        owner = match[1] if match else ACCOUNTS.cached_web_owner(AUTHORIZATION_GENERATION)
    current = ACCOUNTS.saved_cache.web_policy_stamps(owner)
    generation = AUTHORIZATION_GENERATION
    previous = OBSERVED_WEB_POLICY[1] if OBSERVED_WEB_POLICY and OBSERVED_WEB_POLICY[0] == generation else None
    if previous is None:
        OBSERVED_WEB_POLICY = generation, current
        return any(pending is not None for _, pending, _ in current.values())
    resolved = {}
    changed = False
    # Until the UID is known, a policy update for any possible owner can
    # invalidate images already issued to this session.
    owners = {owner} if owner is not None else current.keys() | previous.keys()
    missing = (None, None, None)
    for uid in owners:
        old_revision, old_pending, old_flags = previous.get(uid, missing)
        revision, pending, flags = current.get(uid, missing)
        # Clearing the account's cache may remove readback values; the account
        # still has the same official settings.
        revision = revision if revision is not None else old_revision
        flags = flags if flags is not None else old_flags
        # A pending write blocks publication until readback. Legacy writers
        # provided no before-image, so keep their conservative revocation.
        legacy_write = (pending != old_pending and any(
            value is not None and "before" not in value for value in (old_pending, pending)))
        changed |= (revision != old_revision or old_flags is not None and flags != old_flags or legacy_write)
        resolved[uid] = revision, pending, flags
    if changed:
        _invalidate_browsing_state()
    OBSERVED_WEB_POLICY = generation, resolved
    return any(pending is not None for _, pending, _ in resolved.values())


def display_settings_changed(owner, generation):
    with SEARCH_SESSION_LOCKS_GUARD:
        if generation != AUTHORIZATION_GENERATION or AUTH_METHOD.get() != "web":
            raise AccountError("revoked", "账号已改变，请重新打开浏览设置。")
        previous = BROWSING_GENERATION
        _observe_web_policy(owner)
        if BROWSING_GENERATION == previous:
            _invalidate_browsing_state()


def check_browsing_request():
    expected = BROWSING_REQUEST_GENERATION.get()
    if expected is not None and expected != BROWSING_GENERATION:
        raise AccountError("content_changed", "浏览设置已更新，请重新加载。")


@contextmanager
def browsing_request():
    with SEARCH_SESSION_LOCKS_GUARD:
        _observe_shared_authorization()
        if _observe_web_policy():
            raise AccountError("settings_pending", "浏览设置正在核对，请稍后刷新。")
        token = BROWSING_REQUEST_GENERATION.set(BROWSING_GENERATION)
    check_token = ACCOUNT_REQUEST_CHECK.set(check_browsing_request)
    try:
        yield
    finally:
        ACCOUNT_REQUEST_CHECK.reset(check_token)
        BROWSING_REQUEST_GENERATION.reset(token)


WEB_DISPLAY_SETTINGS = WebDisplaySettings(ACCOUNTS, CLOUD.context, CLOUD_WEB.post, display_settings_changed,
    revision=lambda: BROWSING_GENERATION)


def reset_search_caches() -> None:
    cancel_all_search_requests()
    ARTISTS.clear()
    with SEARCH_SESSION_LOCKS_GUARD:
        APP_GALLERY.clear()
        ARTWORKS.prune_search()
        SEARCH.clear()


def load_user_profile_ids(
    user_id: str,
    *,
    work_type: str = "all",
    cancel_event: threading.Event | None = None,
) -> list[str]:
    body = search_pixiv_json(build_user_profile_all_url(user_id), cancel_event).get("body") or {}
    if not isinstance(body, dict):
        raise PixivPolicyError("Pixiv 画师作品索引格式异常")
    ids: set[str] = set()
    # Pixiv's index distinguishes manga from illustration/ugoira IDs, but
    # does not distinguish static illustrations from animation; rows still
    # receive the exact type and authorization checks after batch loading.
    categories = ("illusts", "manga") if work_type == "all" else (
        ("manga",) if work_type == "manga" else ("illusts",)
    )
    for category in categories:
        rows = body.get(category)
        candidates = rows.keys() if isinstance(rows, dict) else (rows if isinstance(rows, list) else [])
        for artwork_id in candidates:
            clean = str(artwork_id or "")
            if valid_pixiv_id(clean):
                ids.add(clean)
    return sorted(ids, key=int, reverse=True)


def load_user_profile_works(
    user_id: str,
    artwork_ids: list[str],
    *,
    cancel_event: threading.Event | None = None,
) -> list[dict]:
    body = search_pixiv_json(build_user_profile_works_url(user_id, artwork_ids), cancel_event).get("body") or {}
    if not isinstance(body, dict):
        raise PixivPolicyError("Pixiv 画师作品结果格式异常")
    works = body.get("works")
    if works is None:
        works = body
    rows = profile_work_rows(works, artwork_ids)
    # Keep response-container validation above, but isolate individual bad rows
    # before the normal per-artwork policy and field checks.
    return [row for row in rows if isinstance(row, dict)]


def search_user_results(
    query_kind: str, target: str, scope: str, page: int,
    work_type: str, include_ai: bool, *, authorized: bool, fuzzy: bool = False,
    authorization_epoch: int | None = None,
    cancel_event: threading.Event | None = None,
    prefetch: bool = False,
    prefetch_ahead: int = SEARCH_PREFETCH_AHEAD,
    date_range: SearchDateRange | None = None,
    snapshot_id: str = "",
) -> dict:
    raise_if_search_cancelled(cancel_event)
    resolve_source_modes(scope, authorized=authorized)
    if query_kind == "author":
        user_id, resolved_name = ARTISTS.resolve(target, cancel_event=cancel_event)
    else:
        user_id, resolved_name = target, ""
    window = WebSearchPage(
        sessions=SEARCH, normalize=normalize_search_item, scope=scope, page=max(1, int(page)),
        work_type=work_type, include_ai=include_ai, fuzzy=fuzzy, epoch=authorization_epoch,
        date_range=date_range, snapshot_id=snapshot_id, cancel_event=cancel_event,
        prefetch=prefetch, prefetch_ahead=prefetch_ahead,
    )
    return window.artist(query_kind, target, user_id, resolved_name,
                         load_ids=load_user_profile_ids, load_works=load_user_profile_works)


def check_search_revision(revision):
    if revision != AUTH_METHOD.web_search_revision:
        raise AccountError("search_source", "检索方式已更改，请从第一页重新搜索。")


def search_web_tags(window, text, modes, authorize_images, revision):
    """Borrow only a confirmed same-account cookie for the typed tag reader."""
    generation = window.epoch
    previous_check = ACCOUNT_REQUEST_CHECK.get()

    def check(owner=None):
        checked = previous_check()
        with SEARCH_SESSION_LOCKS_GUARD:
            if checked != generation:
                assert_authorization_generation(generation)
            check_search_revision(revision)
            if owner is not None and _observe_web_policy(owner):
                raise AccountError("settings_pending", "请先在网页模式核对 Pixiv 浏览设置。")
        return generation

    token = ACCOUNT_REQUEST_CHECK.set(check)
    try:
        uid, value = verified_search_session(generation, window.cancel_event)
        check(uid)
        result = window.tags(text, modes, fetch=partial(search_pixiv_json, session_value=value),
                             authorize_images=authorize_images, sort_source_generation=None,
                             account_bound=True, search_revision=revision,
                             check_source=partial(check_search_revision, revision))
        check(uid)
        result.update(searchSource="web", webSearchRevision=revision)
        return result
    except AccountError as error:
        if error.kind not in {"reauth", "identity_mismatch"}:
            raise
        with credential_publication():
            check()
            AUTH_METHOD.set("app", web_search_scope="")
        reason = "网页版和 App 登录的账号不同" if error.kind == "identity_mismatch" else "网页登录已失效"
        raise AccountError("search_source", f"{reason}，已关闭网页检索。请用 App 重新搜索。") from error
    finally:
        ACCOUNT_REQUEST_CHECK.reset(token)


def search_pixiv_results(
    tag_query: str | SearchQuery,
    scope: str,
    page: int,
    work_type: str,
    include_ai: bool,
    *,
    authorized: bool,
    fuzzy: bool = False,
    authorization_epoch: int | None = None,
    cancel_event: threading.Event | None = None,
    prefetch: bool = False,
    prefetch_ahead: int = SEARCH_PREFETCH_AHEAD,
    start_date: str = "",
    end_date: str = "",
    snapshot_id: str = "",
    authorize_images: bool = True,
    sort_source_generation: str | None = None,
    search_source: str = "",
    search_revision: int | None = None,
) -> dict:
    raise_if_search_cancelled(cancel_event)
    snapshot_id = parse_search_snapshot_id(snapshot_id)
    app = AUTH_METHOD.get() == "app"
    if app and not authorized:
        raise AccountError("reauth", "请先在「我的账号」完成 App 授权，或选择网页登录")
    if work_type not in {"all", "illustration", "manga", "ugoira"}:
        raise SearchInputError("不支持的作品类型")
    query = parse_search_query(tag_query)
    if query.kind == "pid":
        result = search_artwork_result(
            query.value, scope, page, work_type, include_ai,
            read_detail=read_pixiv_display_detail, check_cancelled=raise_if_search_cancelled, per_page=SEARCH_PER_PAGE,
            authorized=authorized,
            authorization_epoch=authorization_epoch,
            cancel_event=cancel_event,
            date_range=parse_search_date_range(start_date, end_date),
            refresh=app,
        )
        result["snapshotId"] = snapshot_id
        if app:
            result["tag"] = query.original
        return result
    typed_tags = query.kind == "tags" and work_type != "all" and sort_source_generation is None
    with SEARCH_SESSION_LOCKS_GUARD:
        if search_revision is not None:
            check_search_revision(search_revision)
        revision = AUTH_METHOD.web_search_revision
        use_web = not app or (typed_tags and web_search_enabled())
    if search_source and search_source != ("web" if use_web else "app"):
        raise AccountError("search_source", "检索方式已更改，请从第一页重新搜索。")
    if not use_web:
        # A delayed search must never borrow the next login's account.
        generation = authorization_epoch if authorization_epoch is not None else authorization_generation()
        result = APP_GALLERY.search(
            query, scope, page, work_type, include_ai,
            generation=generation, fuzzy=fuzzy, start_date=start_date, end_date=end_date,
            snapshot_id=snapshot_id, cancel_event=cancel_event, prefetch=prefetch,
            sort_source_generation=sort_source_generation,
        )
        if authorize_images:
            ARTWORKS.authorize_works(
                result["items"], authorization_epoch=generation, account_bound=True,
                search_session=("app", snapshot_id) if snapshot_id else None, search_page=page,
            )
        assert_authorization_generation(generation)
        if typed_tags:
            check_search_revision(revision)
            result.update(searchSource="app", webSearchRevision=revision)
        return result
    date_range = parse_search_date_range(start_date, end_date)
    if query.kind in {"uid", "author"}:
        return search_user_results(
            query.kind, query.value, scope, page, work_type, include_ai, authorized=authorized,
            fuzzy=fuzzy, authorization_epoch=authorization_epoch, cancel_event=cancel_event,
            prefetch=prefetch, prefetch_ahead=prefetch_ahead, date_range=date_range, snapshot_id=snapshot_id,
        )
    modes = resolve_source_modes(scope, authorized=authorized)
    window = WebSearchPage(
        sessions=SEARCH, normalize=normalize_search_item, scope=scope, page=max(1, int(page)),
        work_type=work_type, include_ai=include_ai, fuzzy=fuzzy, epoch=authorization_epoch,
        date_range=date_range, snapshot_id=snapshot_id, cancel_event=cancel_event,
        prefetch=prefetch, prefetch_ahead=prefetch_ahead,
    )
    if app:
        return search_web_tags(window, query.value, modes, authorize_images, revision)
    return window.tags(query.value, modes, fetch=search_pixiv_json, authorize_images=authorize_images,
                       sort_source_generation=sort_source_generation)


def _read_pixiv_detail(
    artwork_id: str, allow_r18: bool, *, authorization_epoch: int | None,
    cancel_event: threading.Event | None, network_timeout: float | None, refresh: bool = False,
) -> ArtworkDetail:
    if not artwork_id.isdigit():
        raise PixivPolicyError("无效作品 ID")
    with SEARCH_SESSION_LOCKS_GUARD:
        generation, browsing = AUTHORIZATION_GENERATION, BROWSING_GENERATION
        method = AUTH_METHOD.get()
    timeout = 90 if network_timeout is None else network_timeout
    key = (artwork_id, generation, browsing, allow_r18, authorization_epoch, timeout)
    if refresh:
        # An explicit refresh owns a new source read, even if another refresh is pending.
        key += (object(),)

    def load(event):
        publication = ARTWORKS.claim(artwork_id)
        try:
            return _fetch_pixiv_detail(
                artwork_id, allow_r18, method=method, generation=generation,
                browsing=browsing, authorization_epoch=authorization_epoch,
                cancel_event=event, network_timeout=timeout, publication=publication,
            )
        except (ArtworkVisibilityError, AccountError, RequestBlockedError) as error:
            if not isinstance(error, ArtworkVisibilityError) and error.kind != "not_found":
                raise
            with SEARCH_SESSION_LOCKS_GUARD:
                assert_read_current(event, generation, authorization_epoch)
                if browsing == BROWSING_GENERATION:
                    ARTWORKS.withdraw(artwork_id, publication)
            raise

    try:
        item = DETAIL_RESOURCES.get(key, load, ttl=0, cancel_event=cancel_event,
                                   priority=priority_value(REQUEST_PRIORITY.get()))
    except PreviewCancelledError as exc:
        raise SearchCancelledError("作品详情读取已取消") from exc
    except PreviewBusyError as exc:
        raise RequestDeferredError("request_queue", 2) from exc
    if authorization_generation() != generation:
        raise AuthorizationRevokedError("Pixiv 账号状态已更改，请重新打开作品")
    if browsing != BROWSING_GENERATION:
        raise AccountError("content_changed", "浏览设置已更新，请重新打开作品")
    return item


def _fetch_pixiv_detail(
    artwork_id: str,
    allow_r18: bool,
    *,
    method: str,
    generation: int,
    browsing: int,
    authorization_epoch: int | None,
    publication: tuple[DetailPublication, int],
    cancel_event: threading.Event | None = None,
    network_timeout: float = 90,
) -> ArtworkDetail:
    def observe_audience(rating, login_only):
        if rating == "safe" and not login_only:
            return
        with SEARCH_SESSION_LOCKS_GUARD:
            assert_read_current(cancel_event, generation, authorization_epoch)
            if browsing == BROWSING_GENERATION:
                ARTWORKS.withdraw(artwork_id, publication, audience=(rating, login_only))

    if method == "app":
        check_app_request(generation, cancel_event)
        normalized = APP_GALLERY.detail(
            artwork_id, generation=generation, allow_r18=allow_r18, cancel_event=cancel_event,
            observe_audience=observe_audience,
        )
    else:
        detail_url = f"https://www.pixiv.net/ajax/illust/{artwork_id}?lang=zh"
        pages_url = f"https://www.pixiv.net/ajax/illust/{artwork_id}/pages?lang=zh"
        detail = pixiv_json(detail_url, timeout=network_timeout, cancel_event=cancel_event).get("body") or {}
        assert_read_current(cancel_event, generation, authorization_epoch)
        if not isinstance(detail, dict) or web_detail_id(detail) != artwork_id:
            raise PixivPolicyError("Pixiv 返回的作品 ID 不匹配")

        normalized = normalize_detail(
            detail, lambda: pixiv_json(pages_url, timeout=network_timeout, cancel_event=cancel_event).get("body") or [],
            allow_r18=allow_r18, logged_in=authorization_epoch is not None, observe_audience=observe_audience,
        )
    raise_if_search_cancelled(cancel_event)
    restricted = normalized.get("restriction") in RESTRICTED_CONTENT
    if restricted and authorization_epoch is None:
        raise AuthorizationRevokedError("Pixiv 授权已撤销，请重新打开作品")
    login_only = normalized.get("loginOnly", False)
    epoch = generation if method == "app" else authorization_epoch if restricted or login_only else None
    # The adapters already validate these addresses. Retain only the private
    # download sources before the same fields become browser capabilities.
    sources = tuple(
        {
            quality: urllib.parse.parse_qs(urllib.parse.urlsplit(page[quality]).query).get("url", [""])[0]
            for quality in ("regular", "original")
        }
        for page in normalized["pageImages"]
    )
    with SEARCH_SESSION_LOCKS_GUARD:
        assert_read_current(cancel_event, generation, epoch)
        if browsing != BROWSING_GENERATION:
            raise AccountError("content_changed", "浏览设置已更新，请重新打开作品")
        owner, revision = publication
        owner.check_visible(revision)
        if revision < owner.published and owner.audience != (normalized["restriction"], login_only):
            raise SearchCancelledError("作品可见性已由更新的请求确认")
        ARTWORKS.authorize_works(
            [normalized], authorization_epoch=epoch, account_bound=method == "app", verified_detail=True,
        )
        try:
            raise_if_search_cancelled(cancel_event)
        except (SearchCancelledError, AccountError):
            ARTWORKS.revoke(normalized)
            raise
        return ARTWORKS.store(ArtworkDetail(
            normalized, sources, epoch, browsing, time.monotonic() + 3600, publication,
        ))


class UgoiraSourceChangedError(PixivPolicyError):
    pass


def pixiv_ugoira_meta(
    artwork_id: str,
    *,
    authorization_epoch: int | None = None,
    cancel_event: threading.Event | None = None,
    network_timeout: float | None = None,
    refresh: bool = False,
) -> dict:
    """Fetch the ugoira animation manifest (frame zip URLs and delays)."""
    if authorization_epoch is not None:
        assert_authorization_generation(authorization_epoch)
    try:
        kind = "meta-download" if network_timeout is not None else "meta"
        meta = UGOIRA_RESOURCES.get(
            (kind + "-refresh" if refresh else kind, artwork_id, authorization_epoch),
            lambda event: _fetch_ugoira_meta(artwork_id, authorization_epoch, event, timeout=network_timeout or 25),
            ttl=0 if refresh else 60, cancel_event=cancel_event,
        )
    except (PreviewCancelledError, SearchCancelledError) as exc:
        if authorization_epoch is not None:
            assert_authorization_generation(authorization_epoch)
        if cancel_event is not None:
            raise SearchCancelledError("动图信息读取已取消") from exc
        raise PixivPolicyError("动图信息读取已取消，请重试") from exc
    except PreviewBusyError as exc:
        if network_timeout is None:
            raise
        raise PixivPolicyError("动图资源繁忙，请稍后再试") from exc
    if authorization_epoch is not None:
        assert_authorization_generation(authorization_epoch)
    return meta


def _fetch_ugoira_meta(artwork_id, authorization_epoch, cancel_event, *, timeout=25) -> dict:
    if AUTH_METHOD.get()=="app":
        return APP_GALLERY.ugoira(artwork_id,generation=authorization_generation(),cancel_event=cancel_event)
    body = pixiv_json(build_ugoira_meta_url(artwork_id), timeout=timeout, cancel_event=cancel_event).get("body") or {}
    if not isinstance(body, dict):
        raise PixivPolicyError("Pixiv 动图数据格式异常")
    original_src = str(body.get("originalSrc") or "")
    src = str(body.get("src") or "")
    if not is_allowed_pixiv_url(original_src, image_only=True) or not is_allowed_pixiv_url(src, image_only=True):
        raise PixivPolicyError("invalid image host")
    frames = body.get("frames")
    if not isinstance(frames, list) or not frames or any(
        not isinstance(frame, dict)
        or not str(frame.get("file") or "").strip()
        or not isinstance(frame.get("delay"), int)
        for frame in frames
    ):
        raise PixivPolicyError("Pixiv 动图帧数据格式异常")
    if authorization_epoch is not None:
        assert_authorization_generation(authorization_epoch)
    return {
        "src": src,
        "originalSrc": original_src,
        "mime": str(body.get("mime_type") or "image/jpeg"),
        "frames": [
            {"file": str(frame["file"]), "delay": int(frame["delay"])}
            for frame in frames
        ],
    }


class RequestInputError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = int(status)


# URLError, TimeoutError, and ConnectionError remain covered by OSError.
PIXIV_OPERATION_ERRORS = (
    PixivPolicyError,
    OSError,
    http.client.HTTPException,
    json.JSONDecodeError,
    UnicodeError,
    TypeError,
    ValueError,
    KeyError,
)


def pixiv_error_payload(action: str, exc: Exception, *, saving: bool = False) -> dict:
    if isinstance(exc, ArtworkVisibilityError):
        return {"error": str(exc), "errorKind": "artwork_visibility"}
    payload = {"error": public_pixiv_error(action, exc, saving=saving)}
    if isinstance(exc, RequestDeferredError):
        payload.update(errorKind=exc.kind, retryAfterSeconds=exc.retry_after)
    elif isinstance(exc, (RequestBlockedError, AccountError)):
        payload["errorKind"] = exc.kind
        if isinstance(exc, FilteredDiscoveryPage):
            payload["batch"] = exc.batch
    return payload


def public_pixiv_error(action: str, exc: Exception, *, saving: bool = False) -> str:
    data_error = isinstance(exc, (TypeError, ValueError, KeyError)) and not isinstance(
        exc, (PixivPolicyError, json.JSONDecodeError, OSError))
    if data_error:
        HTTP_LOG.exception("Unexpected %s data-processing failure", action)
    if isinstance(exc, urllib.error.HTTPError):
        if exc.code in {401, 403}:
            detail = "Pixiv 拒绝了访问，请检查登录状态或作品权限"
        elif exc.code == 429:
            detail = "Pixiv 请求过于频繁，请稍后重试"
        else:
            detail = "Pixiv 暂时返回异常响应"
    elif isinstance(exc, PixivPolicyError):
        detail = str(exc) or "请求不符合安全策略"
    elif isinstance(exc, (json.JSONDecodeError, UnicodeError)) or data_error:
        detail = "Pixiv 返回的数据格式异常"
    else:
        failure = classify_network_error(exc)
        labels = {
            "timeout": "连接超时",
            "refused": "连接被拒绝",
            "tls": "TLS 握手或连接异常",
            "certificate": "证书校验失败，请检查系统时间和代理证书信任",
            "tls_protocol": "TLS 协议异常，请检查本地代理协议与端口",
            "dns": "域名解析失败",
            "reset": "网络连接被重置或传输中断",
            "proxy": "本地代理隧道连接失败",
            "http": "Pixiv 暂时返回异常响应",
            "unavailable": "网络连接中断或不可用",
        }
        detail = labels.get(failure.kind, "网络连接中断或不可用")
        if failure.code in {"TLS_EOF", "UNEXPECTED_EOF_WHILE_READING"}:
            detail = "TLS 连接被提前关闭"
        if (
            saving
            and failure.kind == "unavailable"
            and isinstance(exc, OSError)
            and not isinstance(
                exc, (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException)
            )
        ):
            detail = "目标目录不可写、磁盘空间不足或文件被占用"
    return f"{action}失败：{detail}"


@contextmanager
def _fetch_ugoira_source(
    item: dict, quality: str, staging_root: Path | None, *,
    authorization_epoch: int | None,
    cancel_event: threading.Event | None,
    maximum_bytes: int = MAX_UGOIRA_BYTES,
):
    artwork_id = str(item.get("id") or "")
    HTTP_LOG.info("download artwork=%s stage=animation-metadata", artwork_id)
    meta = pixiv_ugoira_meta(artwork_id, authorization_epoch=authorization_epoch, cancel_event=cancel_event, network_timeout=90)
    url_field = "originalSrc" if quality == "original" else "src"
    # Temporary files keep large ZIPs and encoded outputs off the Python heap.
    for attempt in range(2):
        raise_if_search_cancelled(cancel_event)
        zip_url = meta[url_field]
        with tempfile.TemporaryFile(dir=staging_root) as source:
            HTTP_LOG.info("download artwork=%s stage=archive", artwork_id)
            pixiv_request(zip_url, image_only=True, cancel_event=cancel_event,
                          max_bytes=maximum_bytes, output=source, timeout=90,
                          max_duration=ANIMATION_DOWNLOAD_SECONDS, download=True, archive=True)
            source.seek(0)
            entries = ugoira_zip_members(source)
            if entries != {frame["file"] for frame in meta["frames"]}:
                if attempt:
                    break
                meta = pixiv_ugoira_meta(artwork_id, authorization_epoch=authorization_epoch,
                                        cancel_event=cancel_event, network_timeout=90, refresh=True)
                # The bytes already fetched may match the newer manifest when
                # Pixiv updates the content at the same URL.
                if meta[url_field] != zip_url or entries != {frame["file"] for frame in meta["frames"]}:
                    continue
            source.seek(0)
            raise_if_search_cancelled(cancel_event)
            if item.get("restriction") in RESTRICTED_CONTENT and authorization_epoch is not None:
                assert_authorization_generation(authorization_epoch)
            yield source, meta, zip_url
            return
    raise PixivPolicyError("Pixiv 动图帧表与 ZIP 内容不一致，请稍后重试")


def _animation_source_key(artwork_id: str, quality: str):
    with SEARCH_SESSION_LOCKS_GUARD:
        return workspace_scope(), AUTHORIZATION_GENERATION, BROWSING_GENERATION, artwork_id, quality


@contextmanager
def _download_ugoira_source(
    item: dict, quality: str, staging_root: Path, *,
    authorization_epoch: int | None, ugoira_format: str,
    cancel_event: threading.Event | None,
):
    if ugoira_format == "mp4":
        try:
            require_mp4_encoder()
        except UgoiraExportError as exc:
            exc.artwork_id = str(item["id"])
            raise
    with DOWNLOAD_AHEAD.take(_animation_source_key(str(item["id"]), quality), cancel_event) as prepared:
        if prepared is not None:
            raise_if_search_cancelled(cancel_event)
            HTTP_LOG.info("download artwork=%s stage=archive-reused", item["id"])
            yield prepared
            return
    with _fetch_ugoira_source(
        item, quality, staging_root, authorization_epoch=authorization_epoch,
        cancel_event=cancel_event,
    ) as prepared:
        yield prepared


def _stage_ugoira_source(
    item: dict, folder: Path, staging_root: Path, source: BinaryIO, meta: dict, zip_url: str,
    *, staged: list[PublishedFileOwnership], authorization_epoch: int | None, ugoira_format: str,
    cancel_event: threading.Event | None, naming_rule: NamingRule | None = None,
) -> None:
    artwork_id = str(item.get("id") or "")
    stem = artwork_file_stem(item, None, naming_rule)
    if ugoira_format != "source":
        raise_if_search_cancelled(cancel_event)
        HTTP_LOG.info("download artwork=%s stage=convert format=%s frames=%d", artwork_id, ugoira_format, len(meta["frames"]))
        with tempfile.TemporaryFile(dir=staging_root) as converted:
            try:
                export_ugoira(source, meta["frames"], ugoira_format,
                              output=converted, cancel_event=cancel_event)
            except UgoiraCancelledError:
                raise SearchCancelledError("动图转换已取消") from None
            except UgoiraExportError as exc:
                exc.artwork_id = artwork_id
                raise
            raise_if_search_cancelled(cancel_event)
            if item.get("restriction") in RESTRICTED_CONTENT and authorization_epoch is not None:
                assert_authorization_generation(authorization_epoch)
            converted.seek(0)
            staged.append(create_staged_file(staging_root, folder / f"{stem}.{ugoira_format}", converted))
        return
    verify_source_frames(source, lambda: raise_if_search_cancelled(cancel_event))
    manifest = json.dumps(
        {"mime": meta["mime"], "frames": meta["frames"], "source": zip_url},
        ensure_ascii=False, indent=2,
    ).encode("utf-8")
    archive = create_staged_file(staging_root, folder / f"{stem}.zip", source)
    staged.append(archive)
    archive.frames = create_staged_file(staging_root, folder / f"{stem}.frames.json", manifest)
    staged.append(archive.frames)


def stage_artwork_groups(
    session: DownloadSession, plan: DownloadPlan, staging_root: Path, staged: list[PublishedFileOwnership], *,
    resolve: Callable,
) -> list[DownloadGroup]:
    """Prepare sources concurrently and order the staged files in selection order."""
    cancel_event = session.cancel
    selected: dict[int, DownloadGroup] = {}

    def expand(index, detail, stop):
        raise_if_search_cancelled(stop)
        group = select_download(plan, detail, LOCAL_CATALOG)
        selected[index] = group
        yield from group.sources(index, plan.quality)

    @contextmanager
    def prepare(job, stop):
        group, page, remote = job.payload
        detail = group.detail
        detail.check_download()
        if page is None:
            with _download_ugoira_source(
                detail.item, plan.quality, staging_root, authorization_epoch=detail.authorization_epoch,
                ugoira_format=group.output_format, cancel_event=stop,
            ) as animation:
                yield job, animation
        else:
            with tempfile.TemporaryFile(dir=staging_root) as source:
                _, content_type = pixiv_request(
                    remote, image_only=True, cancel_event=stop, output=source,
                    timeout=60, max_duration=180, download=True,
                )
                extension = image_extension(content_type)
                verify_download_image(source, extension, check=lambda: raise_if_search_cancelled(stop))
                yield job, (source, extension)

    def consume(prepared, stop):
        job, source_data = prepared
        group, page, _ = job.payload
        detail = group.detail
        detail.check_download()
        # The consumer is serial. Register each handle immediately, including
        # the first file of a pair if writing the companion fails.
        first = len(staged)
        if page is None:
            source, meta, zip_url = source_data
            if plan.batch and len(plan.groups) == 1:
                start_animation_lookahead(session, plan)
            _stage_ugoira_source(
                detail.item, group.directory, staging_root, source, meta, zip_url,
                staged=staged, authorization_epoch=detail.authorization_epoch, ugoira_format=group.output_format,
                cancel_event=stop, naming_rule=plan.naming_rule,
            )
        else:
            source, extension = source_data
            stem = artwork_file_stem(detail.item, page, plan.naming_rule)
            staged.append(create_staged_file(staging_root, group.directory / f"{stem}.{extension}", source))
        group.staged[job.order[1]] = staged[first:]

    if len(plan.groups) == 1:
        # No need for a second pool when there is only one detail to resolve.
        detail = resolve(next(iter(plan.groups)), cancel_event)
        metrics = consume_downloads(
            expand(0, detail, cancel_event), prepare, consume, cancel_event=cancel_event,
            check=raise_if_search_cancelled, width=REQUEST_COORDINATOR.download_width,
            maximum=MAX_DOWNLOAD_SLOTS,
        )
    else:
        metrics = stream_downloads(
            plan.groups, resolve, expand, prepare, consume, cancel_event=cancel_event,
            check=raise_if_search_cancelled, width=REQUEST_COORDINATOR.download_width,
            detail_width=REQUEST_COORDINATOR.detail_width, maximum=MAX_DOWNLOAD_SLOTS,
        )
    groups = [selected[index] for index in range(len(plan.groups))]
    staged[:] = [file for group in groups for file in group.files]
    HTTP_LOG.info("download pipeline sources=%d peak=%d seconds=%.3f",
                  metrics["sources"], metrics["peakSources"], metrics["seconds"])
    return groups


@contextmanager
def download_authorization(expected: DownloadIdentity | None = None):
    """Keep the identity check and the queue read under the same account lock."""
    with SEARCH_SESSION_LOCKS_GUARD:
        authorized, epoch = validated_authorization()
        identity = DownloadIdentity(workspace_scope(), AUTHORIZATION_GENERATION, authorized, epoch)
        if expected is not None and expected != identity:
            raise AuthorizationRevokedError("Pixiv 账号状态已更改，请重新确认下载")
        yield identity


def start_animation_lookahead(session: DownloadSession, plan: DownloadPlan):
    """Prepare up to two saved batches within a bounded disk allowance."""
    depth = REQUEST_COORDINATOR.download_lookahead()
    if session.queue_id is None or not depth:
        return
    try:
        task = session.check_head(depth=3)
        if not task or task["kind"] != "batch" or len(task["remainingChunks"]) < 2:
            return
        upcoming = [chunk for chunk in task["remainingChunks"][1:1 + depth]
                    if len(chunk["groups"]) == 1 and chunk["groups"][0]["pages"] == [0]]
        quality = plan.quality
        save_root = plan.root
        # Reserve room for the current converted output and its owned copy.
        # Two equally bounded future archives total at most one GiB even
        # when the foreground archive limit is configured above 512 MiB.
        reserve = 2 * MAX_UGOIRA_BYTES + 64 * 1024 * 1024
        if (plan.ugoira_format == "mp4"
                and save_root.stat().st_dev == Path(tempfile.gettempdir()).stat().st_dev):
            reserve += MAX_UGOIRA_TEMP_BYTES
        headroom = shutil.disk_usage(save_root).free - reserve
        source_limit = min(MAX_UGOIRA_BYTES, MAX_AHEAD_BYTES // 2, max(0, headroom) // max(1, len(upcoming)))
        if source_limit <= 0:
            DOWNLOAD_AHEAD.clear(wait=True, queue=session.queue_id)
            return
        keys = {_animation_source_key(chunk["groups"][0]["id"], quality) for chunk in upcoming}
        DOWNLOAD_AHEAD.retain(keys, queue=session.queue_id)

        @contextmanager
        def prepare(chunk, stop):
            artwork_id = chunk["groups"][0]["id"]

            session.check_upcoming(chunk)
            detail = read_pixiv_download_detail(
                artwork_id, allow_r18=session.identity.authorized, authorization_epoch=session.identity.epoch,
                cancel_event=stop, network_timeout=90,
            )
            item = detail.item
            if str(item["id"]) != artwork_id or item.get("workType") != "ugoira":
                yield None
                return
            context = build_download_context(chunk["context"]["kind"], chunk["context"]["value"])
            upcoming_plan = replace(plan, groups={artwork_id: [0]}, context=context)
            if not select_download(upcoming_plan, detail, LOCAL_CATALOG).pages:
                yield None
                return
            with secure_staging_directory(save_root, prefix=".moku-ahead-") as cache_root:
                with _fetch_ugoira_source(
                    item, quality, cache_root, authorization_epoch=detail.authorization_epoch,
                    cancel_event=stop, maximum_bytes=source_limit,
                ) as prepared:
                    session.check_upcoming(chunk)
                    raise_if_search_cancelled(stop)
                    yield prepared

        for chunk in upcoming:
            key = _animation_source_key(chunk["groups"][0]["id"], quality)
            DOWNLOAD_AHEAD.start(key, lambda stop, chunk=chunk: prepare(chunk, stop), session.cancel,
                                 hold=True, queue=session.queue_id)
    except (OSError, sqlite3.Error, PixivPolicyError, RequestInputError) as exc:
        HTTP_LOG.info("download lookahead skipped category=%s", type(exc).__name__)


def execute_download(session: DownloadSession, data: dict, *, batch: bool) -> tuple[dict, int]:
    try:
        plan = DownloadPlan.from_request(data, batch=batch, default_root=DOWNLOADS)
    except ValueError as exc:
        return {"error": str(exc)}, 400

    try:
        groups, saved, cleanup_pending = publish_download(
            session, plan, read_detail=read_pixiv_download_detail, stage=stage_artwork_groups,
            check=raise_if_search_cancelled, credential_publication=credential_publication,
        )
    except AuthorizationRevokedError as exc:
        return {"error": str(exc)}, 403
    except UgoiraExportError as exc:
        return {"error": public_pixiv_error("动图转换", exc),
                "conversionFailure": {"artworkId": exc.artwork_id, "code": exc.code}}, 422
    except PIXIV_OPERATION_ERRORS as exc:
        HTTP_LOG.warning("download failed category=%s", type(exc).__name__)
        return pixiv_error_payload("批量下载" if batch else "Pixiv 下载", exc, saving=True), 502

    return finish_download(
        plan, groups, saved, cleanup_pending, catalog=LOCAL_CATALOG, history=DOWNLOAD_HISTORY,
    ), 200


class Handler(SimpleHTTPRequestHandler):
    request_body_timeout = 15.0
    # The first parallel script and style requests otherwise each initialize
    # the system MIME database (including the Windows registry).
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
        ".css": "text/css",
        ".ico": "image/x-icon",
    }

    def setup(self):
        super().setup()
        self.connection.settimeout(self.request_body_timeout)

    def log_message(self, _format, *args):
        safe_path = urllib.parse.urlsplit(str(self.path or "")).path or "/"
        status = str(args[1]) if len(args) > 1 else "-"
        size = str(args[2]) if len(args) > 2 else "-"
        HTTP_LOG.info("%s %s %s bytes=%s", self.command, safe_path, status, size)

    def end_headers(self):
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def translate_path(self, path):
        try:
            return str(resolve_web_path(WEB, path))
        except PixivPolicyError:
            return str(WEB / "__not_found__")

    def send_json(self, obj, code=200, *, before_send: Callable[[], None] | None = None, publication=None):
        if code == 502 and obj.get("errorKind") in {"upstream_rate_limit", "request_queue"}:
            code = 503
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        # Read ownership can change while the response is being encoded.
        with publication() if publication is not None else nullcontext():
            if before_send is not None:
                before_send()
            try:
                if code == 502 and obj.get("errorKind") in {"verification_required", "authentication_required", "access_denied", "artwork_visibility"}:
                    code = 403
                self.send_response(code)
                if obj.get("errorKind") == "upstream_rate_limit":
                    self.send_header("Retry-After", str(obj["retryAfterSeconds"]))
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
                return

    def send_bytes(self, raw: bytes, content_type: str, cache_control: str, *, publication=None) -> bool:
        try:
            with publication() if publication is not None else nullcontext():
                self.send_response(200)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("Cache-Control", cache_control)
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
            self.wfile.write(raw)
            return True
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, TimeoutError):
            return False

    @contextmanager
    def _watch_media_client(self, registered: threading.Event | None):
        cancel = registered if registered is not None else threading.Event()
        finished = threading.Event()
        connection = self.connection

        def watch():
            while not finished.wait(.05) and not cancel.is_set():
                try:
                    # Peek after the headers have been read. A later HTTP
                    # request, if already buffered by the socket, stays intact.
                    readable, _, _ = select.select([connection], [], [], 0)
                    if not readable or connection.recv(1, socket.MSG_PEEK):
                        continue
                except (OSError, ValueError):
                    pass
                cancel.set()
                return

        watcher = threading.Thread(target=watch, name="moku-media-client", daemon=True)
        watcher.start()
        try:
            yield cancel
        finally:
            finished.set()
            watcher.join(.2)

    def read_body(self, max_bytes: int) -> bytes:
        if self.headers.get("Transfer-Encoding"):
            raise RequestInputError(400, "请求不支持 Transfer-Encoding")
        lengths = self.headers.get_all("Content-Length") or []
        if len(lengths) != 1:
            raise RequestInputError(411, "请求必须提供一个 Content-Length")
        try:
            length = int(lengths[0])
        except (TypeError, ValueError) as exc:
            raise RequestInputError(400, "Content-Length 无效") from exc
        if length < 0:
            raise RequestInputError(400, "Content-Length 不能为负数")
        if length > max(0, int(max_bytes)):
            raise RequestInputError(413, "请求正文过大")
        try:
            raw = self.rfile.read(length)
        except TimeoutError as exc:
            raise RequestInputError(408, "读取请求正文超时") from exc
        if len(raw) != length:
            raise RequestInputError(400, "请求正文不完整")
        return raw

    def read_json_object(self, max_bytes: int) -> dict:
        raw = self.read_body(max_bytes)
        try:
            data = json.loads(raw or b"{}")
        except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
            raise RequestInputError(400, "请求正文不是有效 JSON") from exc
        if not isinstance(data, dict):
            raise RequestInputError(400, "请求正文必须是 JSON 对象")
        return data

    def _reject_untrusted_api_get(self, path: str) -> bool:
        if not path.startswith("/api/"):
            return False
        if not trusted_local_request(self):
            self.send_json({"error": "请求只允许本机同源界面调用"}, 403)
            return True
        if BACKEND_STOP.is_set():
            self.send_json({"error": "应用正在退出，请重新打开"}, 503)
            return True
        image_capability = path in {"/api/pixiv/image", "/api/source-search/image"}
        if path != "/api/health" and not image_capability and not valid_request_token(self):
            self.send_json({"error": "请求授权令牌无效"}, 403)
            return True
        return False

    def do_GET(self):
        try:
            path = urllib.parse.urlsplit(self.path).path
            browsing = path.startswith("/api/pixiv/") or path in {"/api/discovery", "/api/popularity"} or (
                path.startswith("/api/account/") and path != "/api/account/authorization")
            if browsing:
                with browsing_request():
                    return self._dispatch_get()
            return self._dispatch_get()
        except (OSError, AccountError) as error:
            return self._local_operation_error(error)

    def _local_operation_error(self, error):
        HTTP_LOG.warning("Local %s operation failed", self.command, exc_info=True)
        message = str(error) if isinstance(error, AccountError) else "本机操作失败，请稍后重试"
        kind = error.kind if isinstance(error, AccountError) else "local_operation_failed"
        status = 409 if kind in {"revoked", "content_changed"} else 503
        return self.send_json({"error": message, "errorKind": kind}, status)

    def _dispatch_get(self):
        request = urllib.parse.urlparse(self.path)
        if self._reject_untrusted_api_get(request.path):
            return
        if request.path in {"/", "/index.html"}:
            return self._get_index()
        if request.path.startswith("/api/source-search/"):
            return self._get_source_search(request)
        if request.path == "/api/health":
            return self._get_health()
        if request.path == "/api/updates":
            return self.send_json(APP_UPDATES.snapshot())
        if request.path in {"/api/settings", "/api/cloud/state"}:
            return self._get_cloud(request)
        if request.path == "/api/settings/pixiv":
            return self._get_display_settings(request)
        if request.path.startswith("/api/account/"):
            return self._get_account(request)
        if request.path == "/api/discovery":
            return self._get_discovery(request)
        if request.path == "/api/popularity":
            return self._get_popularity(request)
        if request.path == "/api/ui/guide":
            try:
                return self.send_json({"seen": GUIDE_SEEN_MARKER.is_file()})
            except OSError:
                return self.send_json({"error": "无法读取使用说明记录，请检查资料目录"}, 500)
        if request.path == "/api/status":
            return self._get_status()
        if request.path == "/api/library/statistics":
            return self.send_json(*statistics_response(DOWNLOAD_HISTORY, request.query))
        if request.path == "/api/library/history":
            return self.send_json(*history_response(DOWNLOAD_HISTORY, request.query))
        if request.path == "/api/library/catalog":
            return self.send_json(*catalog_response(LOCAL_CATALOG, request.query))
        if request.path == "/api/workspace":
            return self._get_workspace()
        if request.path == "/api/network/policy":
            try:
                return self.send_json(REQUEST_COORDINATOR.snapshot())
            except (PixivPolicyError, OSError) as exc:
                return self.send_json({"error": str(exc)}, 503)
        if request.path == "/api/network/diagnose":
            return self._get_network_diagnosis()
        if request.path.startswith("/api/pixiv/"):
            try:
                ensure_network_opener_current()
            except PIXIV_OPERATION_ERRORS as exc:
                return self.send_json(pixiv_error_payload("Pixiv 连接", exc), 502)
        if request.path == "/api/pixiv/search":
            return self._get_pixiv_search(request)
        artist_match = re.fullmatch(r"/api/pixiv/artist/(\d+)(/overview)?", request.path)
        if artist_match or request.path == "/api/pixiv/artists":
            return self._get_pixiv_artist(request, artist_match)
        artwork_match = re.fullmatch(r"/api/pixiv/artwork/(\d+)", request.path)
        if artwork_match:
            return self._get_pixiv_detail(request, artwork_match.group(1))
        ugoira_match = re.fullmatch(r"/api/pixiv/ugoira/(\d+)", request.path)
        if ugoira_match:
            return self._get_pixiv_ugoira(request, ugoira_match.group(1))
        if request.path == "/api/pixiv/image":
            return self._get_pixiv_image(request)
        super().do_GET()

    def _get_index(self):
        page = (WEB / "index.html").read_bytes()
        try:
            theme = CLOUD_STATE.preferences(None)["themeMode"]
        except (OSError, sqlite3.Error, ValueError):
            HTTP_LOG.warning("Unable to load startup theme", exc_info=True)
            theme = "system"
        page = page.replace(b'data-theme-mode="system"', f'data-theme-mode="{theme}"'.encode("ascii"), 1)
        return self.send_bytes(page, "text/html; charset=utf-8", "no-store")

    def _get_source_search(self, request):
        try:
            query = query_values(request.query)
            if request.path == "/api/source-search/settings":
                return self.send_json(SOURCE_SEARCH.settings())
            if request.path == "/api/source-search/cache-state":
                return self.send_json(SOURCE_SEARCH.cache_state())
            if request.path == "/api/source-search/job":
                return self.send_json(SOURCE_SEARCH.snapshot(query.get("id", "")))
            if request.path == "/api/source-search/receipt":
                return self.send_json(SOURCE_SEARCH.receipt(query.get("requestId", "")))
            if request.path == "/api/source-search/image":
                return SOURCE_SEARCH.image(query.get("token", ""), deliver=lambda raw, publication:
                    self.send_bytes(raw, "image/jpeg", "no-store", publication=publication))
            return self.send_json({"error": "not found"}, 404)
        except SourceSearchError as exc:
            return self.send_json({"error": str(exc)}, exc.status)
        except OSError:
            return self.send_json({"error": "无法读取搜图设置或 API Key，请检查本机访问权限。"}, 500)

    def _get_health(self):
        payload = {
            "ok": True,
            "applicationId": APPLICATION_ID,
            "codeGeneration": CODE_GENERATION,
            "instanceId": INSTANCE_ID,
            "protocolVersion": PROTOCOL_VERSION,
            "version": __version__,
            "animationFormats": export_formats(),
        }
        if health_request_may_disclose_token(self):
            payload["requestToken"] = REQUEST_TOKEN
        return self.send_json(payload)

    def _get_status(self):
        try:
            policy = REQUEST_COORDINATOR.snapshot()
            auth = auth_status_snapshot()
        except (PixivPolicyError, OSError, sqlite3.Error) as exc:
            return self.send_json({"error": str(exc)}, 503)
        logged_in = bool(auth["loggedIn"])
        return self.send_json({
            **auth,
            "mode": "pixiv-authorized" if logged_in else "pixiv-public",
            "authAvailable": True,
            "r18Available": logged_in and auth["browsingPolicyStatus"] == "ready",
            "message": "Pixiv 本机授权会话" if logged_in else "Pixiv 公开全年龄模式",
            "network": public_network_state(windows_proxy_state()),
            "requestPolicy": {**policy, "browserProfile": getattr(PIXIV_OPENER, "profile", "compatibility")},
        })

    def _get_workspace(self):
        try:
            with SEARCH_SESSION_LOCKS_GUARD:
                generation = authorization_generation()
                scope, prior_scope = workspace_ownership()
            result = WORKSPACE_STORE.load(scope)
        except (OSError, ValueError, sqlite3.Error):
            return self.send_json({"error": "无法读取采集篮和未完成任务"}, 500)
        with SEARCH_SESSION_LOCKS_GUARD:
            if generation != authorization_generation() or scope != workspace_scope():
                return self.send_json({"error": "Pixiv 账号状态已更改，请重新读取采集篮"}, 409)
            result["authorizationGeneration"] = generation
            result["priorScope"] = prior_scope
            return self.send_json(result)

    def _get_network_diagnosis(self):
        state = windows_proxy_state()
        try:
            selected_proxy = refresh_network_opener()
        except PIXIV_OPERATION_ERRORS as exc:
            return self.send_json(pixiv_error_payload("网络检测", exc), 502)
        checks = run_network_diagnostic_checks()
        result = public_network_state(state, selected_proxy=selected_proxy)
        result["checks"] = checks
        result["summary"] = human_network_summary(state, selected_proxy, checks)
        return self.send_json(result)

    def _get_pixiv_artist(self, request, match):
        query = query_values(request.query)
        request_id = query.get("requestId", "").strip() or secrets.token_urlsafe(24)
        try:
            page = int(query.get("page", "1"))
        except ValueError as exc:
            return self.send_json({"error": str(exc)}, 400)
        try:
            def capture_artist_identity():
                connected, epoch, generation = read_authorization_snapshot()
                if not connected and AUTH_METHOD.get() == "app":
                    raise AccountError("reauth", "请先在「我的账号」完成 App 授权")
                return connected, epoch, generation

            with READ_SCOPES.request(request_id, capture_identity=capture_artist_identity) as lease:
                generation = lease.generation
                cancel_event = lease.cancel_event
                kind = "candidates" if match is None else "overview" if match.group(2) else "profile"
                target = query.get("name", "") if match is None else match.group(1)
                options = dict(generation=generation, page=page, cancel_event=cancel_event,
                               refresh=query.get("refresh", "") == "1")
                if AUTH_METHOD.get() == "app":
                    result = APP_GALLERY.artist(kind, target, **options)
                else:
                    result = ARTISTS.read(kind, target, logged_in=lease.authorization_epoch is not None, **options)
                if authorization_generation() != generation:
                    raise AuthorizationRevokedError("作者读取期间账号已变更，请重试")
                if kind == "overview":
                    ARTWORKS.authorize_works(
                        result["featured"], authorization_epoch=lease.authorization_epoch,
                        account_bound=lease.authorization_epoch is not None,
                    )
                else:
                    profiles = result["candidates"] if kind == "candidates" else [result]
                    ARTWORKS.authorize_profiles(profiles, ("avatar", "background"), id_key="userId", id_prefix="artist:")
                if authorization_generation() != generation:
                    raise AuthorizationRevokedError("作者读取期间账号已变更，请重试")
                return self.send_json(result, before_send=lease.check)
        except SearchInputError as exc:
            return self.send_json({"error": str(exc)}, 400)
        except (SearchRequestConflictError, SearchRequestLimitError) as exc:
            return self.send_json({"error": str(exc)}, 409)
        except SearchCancelledError:
            return self.send_json({"error": "作者读取已取消", "cancelled": True}, 409)
        except AuthorizationRevokedError as exc:
            return self.send_json({"error": str(exc)}, 403)
        except PIXIV_OPERATION_ERRORS as exc:
            return self.send_json(pixiv_error_payload("作者资料", exc), 502)

    def _cloud_generation(self, data):
        connected, generation, current = read_authorization_snapshot()
        expected = data.get("authorizationGeneration")
        if type(expected) is not int or expected != current:
            raise AccountError("revoked", "账号已改变，请重新打开操作选项")
        if not connected:
            raise AccountError("reauth", "请先在「我的账号」中登录")
        return generation

    def _get_cloud(self, request):
        try:
            with SEARCH_SESSION_LOCKS_GUARD:
                generation, scope = authorization_generation(), workspace_scope()
            if request.path == "/api/settings":
                result = CLOUD_STATE.preferences_snapshot(scope)
                if generation != authorization_generation():
                    raise AccountError("revoked", "账号已改变，请重新读取设置")
                return self.send_json({**result, "authorizationGeneration": generation})
            query = query_values(request.query)
            works, authors = (list(dict.fromkeys(filter(None, query.get(key, "").split(",")))) for key in ("works", "authors"))
            if len(works) + len(authors) > 240 or any(not valid_pixiv_id(value) for value in works + authors):
                raise ValueError("作品或作者 ID 无效")
            connected, generation = validated_authorization()
            if not connected:
                raise AccountError("reauth", "请先在「我的账号」中登录")
            owner, method = CLOUD.context(generation)
            with CLOUD.publication(generation, owner, method) as clear_revision:
                result = CLOUD_STATE.many(owner, method, works, authors)
                status = CLOUD_STATE.sync_status(owner, method)
            assert_authorization_generation(generation)
            return self.send_json({"states": result, "sync": status,
                "owner": owner, "method": method, "authorizationGeneration": generation, "clearRevision": clear_revision},
                publication=lambda: CLOUD.publication(generation, owner, method, revision=clear_revision))
        except (ValueError, sqlite3.Error, OSError, PixivPolicyError) as error:
            return self._cloud_error(error)

    def _cloud_error(self, error, *, publication=None):
        if isinstance(error, AccountError):
            payload = {"error": str(error), "errorKind": error.kind}
            if isinstance(error, CloudActionError):
                payload.update(state=error.state, official=error.official)
            code = 409 if error.kind in {
                "conflict", "revoked", "content_changed", "cache_cleared", "relation_busy", "settings_pending",
            } else 502
            if publication is not None and isinstance(error, CloudActionError):
                try:
                    return self.send_json(payload, code, publication=publication)
                except (AccountError, sqlite3.Error, OSError) as stale:
                    return self._cloud_error(stale)
            return self.send_json(payload, code)
        if isinstance(error, ScanConflictError):
            return self.send_json({"error": str(error), "errorKind": "scan_conflict"}, 409)
        if isinstance(error, NamingConflictError):
            return self.send_json({"error": str(error), "errorKind": "naming_conflict", "state": error.current}, 409)
        if isinstance(error, PixivPolicyError):
            return self.send_json(pixiv_error_payload("云端操作", error), 502)
        if isinstance(error, ValueError):
            return self.send_json({"error": str(error)}, 400)
        return self.send_json({"error": "无法读取或保存云端状态，请检查资料目录及网络"}, 502)

    def _send_display_settings(self, result):
        def check_snapshot():
            assert_authorization_generation(result["authorizationGeneration"])
            if _observe_web_policy():
                raise AccountError("settings_pending", "浏览设置正在核对，请稍后刷新。")
            if result["browsingGeneration"] != BROWSING_GENERATION:
                raise AccountError("content_changed", "浏览设置已更新，请重新读取。")

        with SEARCH_SESSION_LOCKS_GUARD:
            result["workspaceScope"] = workspace_scope()
            return self.send_json(result, before_send=check_snapshot)

    def _get_display_settings(self, request):
        try:
            connected, generation = validated_authorization()
            if not connected:
                raise AccountError("reauth", "请先在登录管理中完成网页登录。")
            if AUTH_METHOD.get() != "web":
                raise AccountError("web_required", "请在「登录管理」中切换到「网页登录」，再修改这些选项。")
            ensure_network_opener_current()
            refresh = query_values(request.query).get("refresh", "") == "1"
            return self._send_display_settings(WEB_DISPLAY_SETTINGS.read(generation, refresh=refresh))
        except (ValueError, sqlite3.Error, OSError, PixivPolicyError) as error:
            return self._cloud_error(error)

    def _post_display_settings(self, data):
        try:
            generation = self._cloud_generation(data)
            if AUTH_METHOD.get() != "web":
                raise AccountError("web_required", "请在「登录管理」中切换到「网页登录」，再修改这些选项。")
            ensure_network_opener_current()
            return self._send_display_settings(WEB_DISPLAY_SETTINGS.change(generation, data.get("key"), data.get("value")))
        except (ValueError, sqlite3.Error, OSError, PixivPolicyError) as error:
            return self._cloud_error(error)

    def _post_cloud(self, data):
        action = self.post_target.path.rsplit("/", 1)[-1]
        publication = None
        try:
            if action == "settings":
                changes, stamp = parse_preference_update(data)
                with SEARCH_SESSION_LOCKS_GUARD:
                    generation = authorization_generation()
                    if type(data.get("authorizationGeneration")) is not int or data["authorizationGeneration"] != generation:
                        raise AccountError("revoked", "账号已改变，请重新打开设置")
                    settings = CLOUD_STATE.save_preferences_snapshot(workspace_scope(), changes, expected_naming_stamp=stamp)
                return self.send_json({**settings, "authorizationGeneration": generation})
            generation = self._cloud_generation(data)
            if action == "clear-cache":
                def invalidate_displays():
                    DISCOVERY.invalidate()
                    POPULARITY.invalidate()
                revision = CLOUD.clear_cache(generation, invalidate_displays)
                return self.send_json({"ok": True, "authorizationGeneration": generation, "clearRevision": revision})
            ensure_network_opener_current()
            owner, method = CLOUD.context(generation)
            with CLOUD.publication(generation, owner, method) as clear_revision:
                pass
            publication = lambda: CLOUD.publication(generation, owner, method, revision=clear_revision)
            if action == "read":
                kind, target = validate_target(data)
                state = CLOUD.read(generation, kind, target)
                return self.send_json({"state": state, "authorizationGeneration": generation}, publication=publication)
            if action == "write":
                try:
                    intent = validate_intent(data)
                except ValueError as error:
                    return self.send_json({"error": str(error), "errorKind": "invalid_intent"}, 400)
                with SEARCH_SESSION_LOCKS_GUARD:
                    assert_authorization_generation(generation)
                    scope = workspace_scope()
                result = CLOUD.mutate(generation, scope, intent)
                assert_authorization_generation(generation)
                return self.send_json({**result, "authorizationGeneration": generation}, publication=publication)
            kind = data.get("kind")
            if not isinstance(kind, str) or kind not in {"bookmark", "follow"} or type(data.get("force", False)) is not bool:
                raise ValueError("同步参数无效")
            result = CLOUD.sync(generation, kind, data.get("force", False))
            assert_authorization_generation(generation)
            return self.send_json({"sync": result, "authorizationGeneration": generation}, publication=publication)
        except (ValueError, sqlite3.Error, OSError, PixivPolicyError) as error:
            return self._cloud_error(error, publication=publication)

    def _post_official_context(self, data):
        author = data.get("author")
        if not isinstance(author, str) or not valid_pixiv_id(author):
            return self.send_json({"error": "作者 ID 无效"}, 400)
        try:
            ensure_network_opener_current()
            connected, generation = validated_authorization()
            if not connected or AUTH_METHOD.get() != "web":
                raise AccountError("method", "官网会话窗口仅用于当前网页登录方式")
            ACCOUNTS.web_owner(generation)
            with SEARCH_SESSION_LOCKS_GUARD:
                assert_authorization_generation(generation)
                value = web_session_cookie_header().get("Cookie", "").removeprefix("PHPSESSID=")
                return self.send_json({"ok": True, "session": value, "authorizationGeneration": generation})
        except (OSError, PixivPolicyError) as error:
            return self._cloud_error(error)

    def _read_pixiv_response(self, query, action, read, *, priority=None, account_cache=False, cache_owned=False):
        """Own an authenticated read from registration through response publication."""
        try:
            request_id = query.get("requestId", "").strip()
            if priority is None:
                priority = 1 if query.get("background", "") == "1" else 0
            with READ_SCOPES.request(request_id, require_account=True, priority=priority,
                    cache_only=query.get("cached", "") == "1" if account_cache else None) as lease:
                generation, cancel_event = lease.generation, lease.cancel_event
                ensure_network_opener_current()
                reply_args = {}
                args = (generation, cancel_event)
                if cache_owned:
                    account = CLOUD.context(generation)
                    with CLOUD.publication(generation, *account) as clear_revision:
                        pass
                    args = (*args, account, clear_revision)
                    reply_args["publication"] = lambda: CLOUD.publication(generation, *account, revision=clear_revision)
                try:
                    result = read(*args)
                except AccountError as error:
                    if not account_cache or error.kind != "cache_miss":
                        raise
                    result = {"cached": False, "authorizationGeneration": generation}
                return self.send_json(result, before_send=lease.check, **reply_args)
        except SearchRequestConflictError as error:
            return self.send_json({"error": str(error)}, 409)
        except (DiscoveryInputError, SearchInputError, SearchRequestLimitError) as error:
            return self.send_json({"error": str(error)}, 400)
        except SearchCancelledError:
            return self.send_json({"cancelled": True}, 499)
        except PIXIV_OPERATION_ERRORS as error:
            if isinstance(error, AccountError) and (cache_owned and error.kind == "cache_cleared"
                    or account_cache and error.kind == "page_changed"):
                return self.send_json(pixiv_error_payload(action + "读取", error), 409)
            return self.send_json(pixiv_error_payload(action + "读取", error), 502)
        except sqlite3.Error:
            return self.send_json({"error": f"{action}缓存读写失败，请检查本地资料目录"}, 500)

    def _get_discovery(self, request):
        query = query_values(request.query)
        try:
            offset = int(query.get("offset", "0"))
        except ValueError:
            return self.send_json({"error": "发现分页无效"}, 400)

        kind = query.get("kind", "recommended")
        def read(generation, cancel_event, account, clear_revision):
            result=DISCOVERY.read(generation=generation,kind=kind,account=account,
                scope=query.get("scope", "all"),mode=query.get("mode", "safe"),rank=query.get("rank", "day"),
                offset=offset,batch=query.get("batch", ""),
                refresh=query.get("refresh", "")=="1",cached=query.get("cached", "")=="1",
                check_cancel=lambda: raise_if_search_cancelled(cancel_event))
            if "items" in result:
                with CLOUD.publication(generation, *account, revision=clear_revision):
                    if result["kind"]=="following":
                        dates={}
                        for item in result["items"]:
                            if item["sortDate"]:
                                stamp=datetime.fromisoformat(item["sortDate"]).astimezone(timezone.utc).isoformat(timespec="seconds")
                                dates[item["userId"]]=max(dates.get(item["userId"],""),stamp)
                        if dates:
                            ACCOUNTS.visits.observe(account[0], dates, initial=False)
                    ARTWORKS.authorize_works(result["items"], authorization_epoch=generation, account_bound=True)
            return result

        return self._read_pixiv_response(query, "发现", read, cache_owned=True)

    def _get_popularity(self, request):
        query=query_values(request.query)
        try:
            include_ai = query.get("includeAi", "true")
            fuzzy = query.get("fuzzy", "false")
            if include_ai not in {"true", "false"} or fuzzy not in {"true", "false"}:
                raise ValueError("搜索筛选无效")
            page = int(query.get("page", "1"))
        except ValueError as error:
            return self.send_json({"error": str(error)}, 400)
        def read(generation, cancel_event, account, clear_revision):
            result=POPULARITY.read(generation=generation,kind=query.get("kind", ""),
                uid=query.get("uid", ""),batch=query.get("batch", ""),mode=query.get("mode", "safe"),
                work_type=query.get("workType", "all"),include_ai=include_ai=="true",
                start=query.get("startDate", ""),end=query.get("endDate", ""),
                index=query.get("index", ""),page=page,
                refresh=query.get("refresh", "")=="1",query=query.get("query", ""),
                fuzzy=fuzzy=="true",cancel_event=cancel_event,account=account,
                check_cancel=lambda: raise_if_search_cancelled(cancel_event))
            with CLOUD.publication(generation, *account, revision=clear_revision):
                ARTWORKS.authorize_works(result["items"], authorization_epoch=generation, account_bound=True)
            return _author_page_for_display(result, generation) if query.get("kind", "") == "author" else result

        return self._read_pixiv_response(query, "排序元数据", read, priority=1, cache_owned=True)

    def _get_account(self, request):
        kind = request.path.removeprefix("/api/account/")
        if kind == "authorization":
            try:
                generation=authorization_generation()
                snapshot = ACCOUNTS.account().snapshot()
                if generation!=authorization_generation():raise AccountError("revoked","账号状态已改变")
                return self.send_json({"connected": snapshot["connected"], "authorization": dict(ACCOUNTS.auth_status)})
            except PIXIV_OPERATION_ERRORS:
                return self.send_json({"error": "授权状态暂时无法读取，请重试"}, 502)
        if kind not in {"profile", "following", "followers", "bookmarks", "tags", "works", "updates"}:
            return self.send_json({"error": "not found"}, 404)
        query = query_values(request.query)
        try:
            offset = int(query.get("offset", "0"))
            scope = query.get("scope", "public")
            tag = query.get("tag", "")
            mode = query.get("mode", "safe")
            page_revision = query.get("pageRevision")
            if not 0 <= offset <= 100000 or scope not in {"public", "private"} or len(tag) > 100 or mode not in CONTENT_MODES:
                raise ValueError("invalid_account_query")
            if page_revision is not None and not re.fullmatch(r"legacy|[a-f0-9]{32}", page_revision):
                raise ValueError("invalid_account_page_revision")
        except ValueError:
            return self.send_json({"error": "账号列表参数无效"}, 400)
        def read(generation, _cancel_event):
            account = CLOUD.context(generation)
            check_updates = kind in {"following", "updates"} and CLOUD_STATE.preferences(workspace_scope())["autoFollowing"]
            result = CLOUD.read_account(generation, account, kind, scope=scope, offset=offset, tag=tag, mode=mode,
                                        refresh=query.get("refresh") == "1", page_revision=page_revision,
                                        check_updates=check_updates)
            ARTWORKS.authorize_profiles([result], ("avatar", "background"), id_key="uid", id_prefix="account:",
                                      restriction="account", authorization_epoch=generation)
            ARTWORKS.authorize_profiles(result.get("people", []), ("avatar",), id_key="id", id_prefix="account-author:",
                                      restriction="account", authorization_epoch=generation)
            if "items" in result:
                ARTWORKS.authorize_works(result["items"], authorization_epoch=generation, account_bound=True)
            if kind == "profile" and account[1] == "web":
                result["workspaceScope"] = workspace_scope()
            return result

        return self._read_pixiv_response(query, "账号资料", read, account_cache=True)

    def _post_account_seen(self, data):
        author = data.get("author")
        authors = data.get("authors")
        feed_scope = data.get("feedScope")
        if "feedScope" in data and (feed_scope not in ("public", "private") or authors is None or "proofs" in data):
            return self.send_json({"error": "新作查看范围无效"}, 400)
        if authors is not None:
            if not isinstance(authors,dict) or len(authors)>500:
                return self.send_json({"error":"已读作者列表无效"},400)
            for identifier,stamp in authors.items():
                if not valid_pixiv_id(identifier) or not isinstance(stamp,str) or len(stamp)>32:
                    return self.send_json({"error":"已读作者或时间无效"},400)
                try:
                    parsed=datetime.fromisoformat(stamp)
                    if parsed.tzinfo is None or parsed.astimezone(timezone.utc).isoformat(timespec="seconds")!=stamp:raise ValueError()
                except ValueError:
                    return self.send_json({"error":"已读时间无效"},400)
        elif not isinstance(author, str) or not valid_pixiv_id(author):
            return self.send_json({"error": "作者 ID 无效"}, 400)
        try:
            generation = self._cloud_generation(data)
            owner, method = CLOUD.context(generation)
            with CLOUD.publication(generation, owner, method, revision=data.get("clearRevision")):
                if feed_scope is not None:
                    accepted = ACCOUNTS.visits.acknowledge(owner, authors, feed_scope=feed_scope)
                elif authors is not None:
                    proofs = data.get("proofs", {})
                    if not isinstance(proofs, dict):
                        return self.send_json({"error":"无法确认新作的已读状态"},400)
                    verified = {author for author, stamp in authors.items()
                                if isinstance(proofs.get(author), str) and proofs[author].isascii() and
                                hmac.compare_digest(proofs[author], _view_date_proof(generation, author, stamp))}
                    accepted = ACCOUNTS.visits.acknowledge(owner, authors, verified=verified)
                else:
                    ACCOUNTS.visits.mark_seen(owner, author)
                    accepted = {}
            assert_authorization_generation(generation)
            if "proofs" in data or feed_scope is not None:
                return self.send_json({"ok": True, "accepted": accepted})
            if authors and accepted.keys() != authors.keys():
                return self.send_json({"error": "尚未核对所展示的作品，请重新读取页面"}, 409)
            return self.send_json({"ok": True})
        except AccountError as error:
            return self._cloud_error(error)
        except PIXIV_OPERATION_ERRORS:
            return self.send_json({"error": "查看状态暂未保存，请重试"}, 502)
        except sqlite3.Error:
            return self.send_json({"error":"查看状态未能写入本机缓存，请重试"},500)

    def _post_account_callback(self, data):
        try:
            with SEARCH_SESSION_LOCKS_GUARD:
                _observe_shared_authorization()
                ACCOUNT_AUTH.receive(data.get("callback"))
            return self.send_json({"ok": True})
        except (ValueError, queue.Full):
            return self.send_json({"error": "本次授权回调无效或已接收"}, 400)

    def _post_desktop_app_connect(self, _data):
        try:
            ensure_network_opener_current()
            with credential_publication():
                generation=AUTHORIZATION_GENERATION
                if AUTH_METHOD.get() != "app":
                    raise AccountError("method", "当前已选择网页登录")
                url = ACCOUNT_AUTH.begin(self.server.server_port, REQUEST_TOKEN, generation)
            return self.send_json({"ok": True, "authorizeUrl": url})
        except PIXIV_OPERATION_ERRORS as error:
            return self.send_json({"error": str(error) if isinstance(error, AccountError) else "暂时无法开始账号授权"}, 502)

    def _post_desktop_app_cancel(self, data):
        url = data.get("authorizeUrl")
        if not isinstance(url, str) or len(url) > 4096:
            return self.send_json({"error": "授权取消参数无效"}, 400)
        ACCOUNT_AUTH.cancel(url)
        return self.send_json({"ok": True})

    def _post_web_search(self, data):
        enabled = data.get("enabled")
        if type(enabled) is not bool:
            return self.send_json({"error": "检索设置无效"}, 400)
        try:
            generation = self._cloud_generation(data)
            revision = data.get("webSearchRevision", AUTH_METHOD.web_search_revision)
            if type(revision) is not int:
                return self.send_json({"error": "检索设置版本无效"}, 400)
            if enabled:
                if revision != AUTH_METHOD.web_search_revision:
                    raise AuthorizationRevokedError("搜索方式已更改，请核对后重新保存。")
                uid, _ = verified_search_session(generation, refresh=True)
            with credential_publication():
                assert_authorization_generation(generation)
                if AUTH_METHOD.get() != "app":
                    raise AccountError("method", "网页登录已直接使用网页检索")
                if revision != AUTH_METHOD.web_search_revision:
                    raise AuthorizationRevokedError("搜索方式已更改，请核对后重新保存。")
                AUTH_METHOD.set("app", web_search_scope=web_search_scope(uid) if enabled else "")
                revision = AUTH_METHOD.web_search_revision
        except AuthorizationRevokedError as error:
            return self.send_json({"error": str(error)}, 409)
        except AccountError as error:
            return self.send_json({"error": str(error), "errorKind": error.kind}, 502)
        except PIXIV_OPERATION_ERRORS as error:
            return self.send_json(pixiv_error_payload("保存搜索设置", error), 502)
        return self.send_json({"webSearchEnabled": enabled, "webSearchRevision": revision,
                               "authorizationGeneration": generation})

    def _post_auth_method(self, data):
        value = data.get("method")
        expected = data.get("authorizationGeneration")
        if not isinstance(value, str) or value not in {"app", "web"} or type(expected) is not int:
            return self.send_json({"error": "登录方式请求无效"}, 400)
        try:
            with credential_publication(), self.server._download_idle:
                if expected != AUTHORIZATION_GENERATION:
                    return self.send_json({"error": "登录状态已改变，请核对后重新选择"}, 409)
                if self.server._download_jobs:
                    return self.send_json({"error": "请等待下载结束后切换登录方式"}, 409)
                changed = value != AUTH_METHOD.get()
                if changed or AUTH_METHOD.needs_repair:
                    AUTH_METHOD.set(value)
                if changed:
                    clear_authorized_state(force=True)
                    try:
                        ACCOUNT_AUTH.close()
                    except (AccountError, OSError):
                        HTTP_LOG.warning("Saved login method; App callback cleanup needs retry", exc_info=True)
                result = {"ok": True, "authMethod": value, "authorizationGeneration": AUTHORIZATION_GENERATION}
        except OSError:
            return self.send_json({"error": "登录方式未能保存，请重试"}, 500)
        return self.send_json(result)

    def _get_pixiv_search(self, request):
        query = query_values(request.query)
        try:
            snapshot_id = parse_search_snapshot_id(query.get("snapshotId", ""))
        except SearchInputError as exc:
            return self.send_json({"error": str(exc)}, 400)
        request_id = query.get("requestId", "").strip() or secrets.token_urlsafe(24)
        snapshot_id = snapshot_id or secrets.token_urlsafe(24)
        search_scope = query.get("mode", "safe")
        identity = read_authorization_snapshot()
        if search_scope in {"r18", "r18g", "all"} and not identity[0]:
            return self.send_json({"error": "限制级搜索需要先完成Pixiv账户授权"}, 403)
        try:
            page = max(1, int(query.get("page", "1")))
        except ValueError:
            page = 1
        policy = SearchReadPolicy(warm=query.get("warm") == "1", prefetch=query.get("prefetch", "").lower() == "true")
        try:
            with READ_SCOPES.request(request_id, capture_identity=lambda: identity, priority=policy.priority) as lease:
                if policy.skip(REQUEST_COORDINATOR.snapshot, lambda: self.server.downloading()):
                    return self.send_json({"prefetchSkipped": True}, before_send=lease.check)
                options = {}
                if query.get("searchSource"):
                    options["search_source"] = query["searchSource"]
                    if "webSearchRevision" in query:
                        try:
                            options["search_revision"] = int(query["webSearchRevision"])
                        except ValueError:
                            raise SearchInputError("检索设置版本无效") from None
                if query.get("startDate") or query.get("endDate"):
                    options.update(start_date=query.get("startDate", ""), end_date=query.get("endDate", ""))
                if policy.prefetch:
                    ahead = query.get("prefetchAhead", "3")
                    if ahead not in {"1", "3"}:
                        raise SearchInputError("预取页数无效")
                    options.update(prefetch=True, prefetch_ahead=int(ahead))
                target = parse_search_query(query.get("tag", "原创"))
                result = search_pixiv_results(
                    target, search_scope, page, query.get("workType", "all"),
                    include_ai=query.get("includeAi", "").lower() == "true",
                    authorized=lease.authorized, authorization_epoch=lease.authorization_epoch,
                    cancel_event=lease.cancel_event, fuzzy=query.get("fuzzy", "").lower() == "true",
                    snapshot_id=snapshot_id, **options,
                )
                if isinstance(result, ArtworkSearchResult) and result.detail is not None:
                    return self.send_json(result, publication=lambda: result.detail.deliver(lease.check))
                if lease.authorized and target.kind in {"uid", "author"}:
                    result = _author_page_for_display(result, lease.generation)

                def check_result():
                    lease.check()
                    if "webSearchRevision" in result:
                        check_search_revision(result["webSearchRevision"])

                return self.send_json(result, before_send=check_result)
        except SearchCancelledError:
            return self.send_json({"error": "搜索已取消", "cancelled": True}, 409)
        except SearchInputError as exc:
            status = 403 if "授权" in str(exc) else 400
            return self.send_json({"error": str(exc)}, status)
        except AuthorizationRevokedError as exc:
            return self.send_json({"error": str(exc)}, 403)
        except sqlite3.Error:
            return self.send_json({"error": "搜索临时索引不可用，请检查临时目录或磁盘空间后重试"}, 502)
        except PIXIV_OPERATION_ERRORS as exc:
            return self.send_json(pixiv_error_payload("Pixiv 搜索", exc), 502)
        except SearchRequestConflictError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except SearchRequestLimitError as exc:
            return self.send_json({"error": str(exc)}, 429)

    def _get_pixiv_detail(self, request, artwork_id: str):
        query = query_values(request.query)
        request_id = query.get("requestId", "").strip() or secrets.token_urlsafe(24)
        try:
            with READ_SCOPES.request(request_id) as lease:
                detail = read_pixiv_display_detail(
                    artwork_id, allow_r18=lease.authorized, authorization_epoch=lease.authorization_epoch,
                    require_thumb=True, cancel_event=lease.cancel_event,
                    refresh=query.get("refresh", "") == "1",
                )

                return self.send_json(detail.item, publication=lambda: detail.deliver(lease.check))
        except SearchInputError as exc:
            return self.send_json({"error": str(exc)}, 400)
        except SearchRequestConflictError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except SearchRequestLimitError as exc:
            return self.send_json({"error": str(exc)}, 429)
        except SearchCancelledError:
            return self.send_json({"error": "作品详情读取已取消", "cancelled": True}, 409)
        except AuthorizationRevokedError as exc:
            return self.send_json({"error": str(exc)}, 403)
        except PIXIV_OPERATION_ERRORS as exc:
            return self.send_json(pixiv_error_payload("作品详情", exc), 502)

    def _get_pixiv_ugoira(self, request, artwork_id: str):
        """Serve ugoira hover previews: frame manifest JSON or the frame zip."""
        query = query_values(request.query)
        mode = query.get("mode", "meta")
        if mode not in {"meta", "zip"}:
            return self.send_json({"error": "mode 无效"}, 400)
        wanted = query.get("version", "")
        if wanted and not re.fullmatch(r"[a-f0-9]{64}", wanted):
            return self.send_json({"error": "动图来源版本无效"}, 400)
        request_id = query.get("requestId", "").strip()
        try:
            with READ_SCOPES.request(request_id) as lease, self._watch_media_client(lease.cancel_event) as cancel_event:
                detail = read_pixiv_download_detail(
                    artwork_id,
                    allow_r18=lease.authorized,
                    authorization_epoch=lease.authorization_epoch,
                    cancel_event=cancel_event,
                )
                item, epoch = detail.item, detail.authorization_epoch
                if item.get("workType") != "ugoira":
                    raise PixivPolicyError("该作品不是动图")

                def publish():
                    return detail.deliver(lease.check, cancel_event)

                meta = pixiv_ugoira_meta(artwork_id, authorization_epoch=epoch, cancel_event=cancel_event)
                version = hashlib.sha256(json.dumps(
                    (meta["src"], meta["mime"], meta["frames"]), sort_keys=True,
                ).encode("utf-8")).hexdigest()
                if mode == "meta":
                    return self.send_json({
                        "frames": meta["frames"], "mime": meta["mime"], "version": version,
                        "width": item.get("width"), "height": item.get("height"),
                    }, publication=publish)
                if wanted and wanted != version:
                    raise UgoiraSourceChangedError("动图帧表已更新，请重试")

                def fetch_zip(event):
                    raw, _content_type = pixiv_request(str(meta["src"]), image_only=True, cancel_event=event)
                    if ugoira_zip_members(BytesIO(raw)) != {frame["file"] for frame in meta["frames"]}:
                        UGOIRA_RESOURCES.discard(("meta", artwork_id, epoch), meta)
                        raise UgoiraSourceChangedError("动图帧表与 ZIP 内容不一致，请重试")
                    return raw

                raw = UGOIRA_RESOURCES.get(
                    ("zip", artwork_id, epoch, version),
                    fetch_zip, ttl=15, cancel_event=cancel_event,
                )

                return self.send_bytes(raw, "application/zip", "private, no-store", publication=publish)
        except SearchInputError as exc:
            return self.send_json({"error": str(exc)}, 400)
        except SearchRequestConflictError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except (SearchRequestLimitError, PreviewBusyError):
            return self.send_json({"error": "动图预览繁忙，请稍后再试",
                                   "errorKind": "request_queue", "retryAfterSeconds": 2}, 429)
        except (SearchCancelledError, PreviewCancelledError):
            return self.send_json({"cancelled": True}, 499)
        except AuthorizationRevokedError as exc:
            return self.send_json({"error": str(exc)}, 403)
        except UgoiraSourceChangedError as exc:
            return self.send_json({"error": str(exc), "errorKind": "ugoira_source_changed"}, 409)
        except PIXIV_OPERATION_ERRORS as exc:
            return self.send_json(pixiv_error_payload("动图预览", exc), 502)

    def _get_pixiv_image(self, request):
        query = query_values(request.query)
        token = query.get("token", "")
        approved = ARTWORKS.lookup(token)
        if approved is None:
            return self.send_json({"error": "图片授权已失效"}, 403)
        try:
            warm = query.get("warm", "")
            priority = 1 if warm == "account" else 2 if warm == "1" else 0
            request_id = query.get("requestId", "").strip()
            with tracked_search_request(request_id) as registered, self._watch_media_client(registered) as cancel_event:
                with read_priority(priority, cancel_event):
                    raw, content_type = pixiv_request(str(approved[2]), image_only=True, cancel_event=cancel_event)
                if not content_type.startswith("image/"):
                    raise PixivPolicyError("Pixiv 返回的不是图片")
                with SEARCH_SESSION_LOCKS_GUARD:
                    web_session = AUTH_METHOD.get() == "web" and bool(web_session_cookie_header())
                cache_control = "no-store" if web_session else ARTWORKS.cache_control(approved)

                @contextmanager
                def publish():
                    with SEARCH_SESSION_LOCKS_GUARD:
                        if _observe_web_policy():
                            raise AccountError("settings_pending", "浏览设置正在核对，请稍后刷新。")
                        ARTWORKS.check_token(approved)
                        raise_if_search_cancelled(cancel_event)
                        with ARTWORKS.publication(token, approved):
                            yield

                return self.send_bytes(raw, content_type, cache_control, publication=publish)
        except SearchInputError as exc:
            return self.send_json({"error": str(exc)}, 400)
        except SearchRequestConflictError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except SearchRequestLimitError as exc:
            return self.send_json({"error": str(exc), "errorKind": "request_queue", "retryAfterSeconds": 2}, 429)
        except SearchCancelledError:
            return self.send_json({"cancelled": True}, 499)
        except AuthorizationRevokedError as exc:
            return self.send_json({"error": str(exc)}, 403)
        except AccountError as exc:
            if exc.kind != "settings_pending":
                raise
            return self.send_json({"error": str(exc), "errorKind": exc.kind}, 503)
        except PIXIV_OPERATION_ERRORS as exc:
            return self.send_json(pixiv_error_payload("图片代理", exc), 502)

    def do_POST(self):
        try:
            self.post_target = urllib.parse.urlsplit(self.path)
            # Relationship confirmation follows account identity; scans also publish browsing rows.
            if self.post_target.path == "/api/cloud/sync":
                with browsing_request():
                    return self._dispatch_post()
            return self._dispatch_post()
        except (OSError, AccountError) as error:
            return self._local_operation_error(error)

    def _dispatch_post(self):
        if BACKEND_STOP.is_set():
            return self.send_json({"error": "应用正在退出，请重新打开"}, 503)
        path = self.post_target.path
        if path.startswith("/api/source-search/"):
            return self._post_source_search(path)
        validate = validate_desktop_auth_request if path in DESKTOP_AUTH_PATHS else validate_mutating_request
        authorization_error = validate(self)
        if authorization_error:
            return self.send_json({"error": authorization_error[1]}, authorization_error[0])
        route = POST_ROUTES.get(path)
        if route is None:
            return self.send_json({"error": "not found"}, 404)
        limit, handler = route
        action = getattr(self, handler)
        try:
            data = self.read_json_object(limit)
        except RequestInputError as exc:
            return self.send_json({"error": str(exc)}, exc.status)
        if path.startswith("/api/workspace/"):
            try:
                with SEARCH_SESSION_LOCKS_GUARD:
                    _observe_shared_authorization()
                    if data.get("scope") != workspace_scope():
                        return self.send_json({"error": "Pixiv 账号状态已更改，请重开窗口或刷新任务"}, 409)
                    return action(data)
            except sqlite3.Error:
                return self.send_json({"error": "本机记录暂时无法读取，请重试"}, 503)
        return action(data)

    def _post_source_search(self, path):
        if path == "/api/source-search/query":
            authorization_error = None if trusted_local_request(self) and valid_request_token(self) else (403, "请求授权无效")
        elif path == "/api/source-search/browser":
            authorization_error = None if trusted_local_request(self) else (403, "只允许本机调用")
        else:
            authorization_error = validate_mutating_request(self)
        if authorization_error:
            return self.send_json({"error": authorization_error[1]}, authorization_error[0])
        try:
            if path == "/api/source-search/query":
                raw = self.read_body(MAX_UPLOAD)
                query = query_values(self.post_target.query, keep_blank_values=True)
                return self.send_json(SOURCE_SEARCH.start(raw, query.get("mode", ""),
                    f"http://127.0.0.1:{self.server.server_port}", request_id=query.get("requestId")))
            data = self.read_json_object(1024 * 1024 if path.endswith("/browser") else 4096)
            if path == "/api/source-search/login":
                return self.send_json(SOURCE_SEARCH.open_login(f"http://127.0.0.1:{self.server.server_port}"))
            if path in {"/api/source-search/continue", "/api/source-search/browser"}:
                identity = data.get("id")
                if not isinstance(identity, str):
                    raise SourceSearchError("查询标识无效")
                if path == "/api/source-search/continue":
                    return self.send_json(SOURCE_SEARCH.continue_api(identity, f"http://127.0.0.1:{self.server.server_port}"))
                return self.send_json(SOURCE_SEARCH.browser(identity, self.headers.get("X-MOKU-Source-Capability", ""), data))
            if path == "/api/source-search/settings":
                return self.send_json(SOURCE_SEARCH.configure(data))
            if path == "/api/source-search/cancel":
                identity, request_id = data.get("id"), data.get("requestId")
                if (identity is None) == (request_id is None) or (identity is not None and not isinstance(identity, str)):
                    raise SourceSearchError("查询标识无效")
                return self.send_json(SOURCE_SEARCH.cancel(identity, request_id=request_id))
            return self.send_json({"error": "not found"}, 404)
        except (SourceSearchError, RequestInputError) as exc:
            return self.send_json({"error": str(exc)}, exc.status)
        except OSError:
            return self.send_json({"error": "无法处理搜图请求，请检查数据文件夹和 Windows 凭据管理器的访问权限。"}, 500)

    def _post_updates(self, data: dict):
        try:
            action=data.get("action")
            if not isinstance(action,str):raise UpdateError("更新操作无效")
            if action=="configure":result=APP_UPDATES.configure(data.get("options"))
            elif action=="cancel":result=APP_UPDATES.cancel_download()
            elif action in {"check","download"}:result=APP_UPDATES.start(action)
            else:raise UpdateError("更新操作无效")
            return self.send_json(result)
        except UpdateError as exc:
            return self.send_json({"error":str(exc)},400)
        except OSError:
            return self.send_json({"error":"无法保存更新设置，请检查资料目录权限"},500)

    def _post_update_restart(self, _data: dict):
        try:return self.send_json(APP_UPDATES.restart())
        except UpdateError as exc:return self.send_json({"ok":False,"error":str(exc)},409)
        except OSError:return self.send_json({"ok":False,"error":"无法准备更新，请检查目录权限和剩余空间"},500)

    def _post_guide_seen(self, data: dict):
        if data.get("seen") is not True:
            return self.send_json({"error": "使用说明状态无效"}, 400)
        try:
            GUIDE_SEEN_MARKER.parent.mkdir(parents=True, exist_ok=True)
            GUIDE_SEEN_MARKER.touch(exist_ok=True)
        except OSError:
            return self.send_json({"error": "无法保存使用说明记录，请检查资料目录"}, 500)
        return self.send_json({"ok": True})

    def _post_request_policy(self, data: dict):
        if data.get("action") == "resume":
            try:
                return self.send_json(REQUEST_COORDINATOR.resume())
            except (PixivPolicyError, OSError):
                return self.send_json({"error": "暂停状态保存失败，请检查资料目录"}, 500)
        mode = data.get("mode")
        if not isinstance(mode, str) or mode not in RequestCoordinator.PROFILES:
            return self.send_json({"error": "请求模式无效"}, 400)
        try:
            state = REQUEST_COORDINATOR.set_mode(mode)
        except (PixivPolicyError, OSError):
            return self.send_json({"error": "请求模式保存失败，请检查资料目录"}, 500)
        if mode != "fast":
            DOWNLOAD_AHEAD.clear()
        return self.send_json(state)

    def _post_logout(self, data: dict):
        generation = data.get("authorizationGeneration")
        if type(generation) is not int:
            return self.send_json({"ok": False, "error": "退出请求缺少有效的授权状态"}, 400)
        try:
            disconnect_authorized_session(generation)
            DOWNLOAD_AHEAD.clear()
            return self.send_json({"ok": True})
        except AuthorizationRevokedError as error:
            return self.send_json({"ok": False, "error": str(error)}, 409)
        except OSError:
            return self.send_json({
                "ok": False,
                "error": "退出未能完成，请重试",
                "errorKind": "logout_cleanup_failed",
            }, 500)

    def _post_desktop_context(self, _data: dict):
        try:
            ensure_network_opener_current()
        except (PixivPolicyError, OSError) as exc:
            return self.send_json({"error": str(exc)}, 503)
        with SEARCH_SESSION_LOCKS_GUARD:
            generation = authorization_generation()
        with PIXIV_NETWORK_LOCK:
            return self.send_json({
                "ok": True, "proxy": PIXIV_PROXY,
                "proxySource": "environment" if normalize_loopback_proxy(os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or "") else "system",
                "authorizationGeneration": generation,
                "language": LOGIN_CONTEXT.accept_language,
                "browserProfile": getattr(PIXIV_OPENER, "profile", "compatibility"),
            })

    def _post_desktop_session(self, data: dict):
        value = data.get("session")
        remember = data.get("remember", False)
        if not isinstance(value, str) or not isinstance(remember, bool):
            return self.send_json({"error": "桌面认证请求格式无效"}, 400)
        generation = data.get("authorizationGeneration")
        if type(generation) is not int:
            return self.send_json({"error": "桌面认证状态无效"}, 400)
        try:
            context = parse_login_context(data["browserContext"]) if data.get("browserContext") is not None else None
            request_id = data.get("requestId") or secrets.token_urlsafe(24)
            with tracked_search_request(request_id) as cancel_event:
                committed_generation = connect_authorized_session(value, remember=remember,
                    expected_generation=generation, cancel_event=cancel_event)
            with credential_publication():
                if committed_generation != AUTHORIZATION_GENERATION:
                    raise AccountError("revoked", "账户状态已变化，请重新打开登录窗口")
                if context is not None:
                    global LOGIN_CONTEXT
                    LOGIN_CONTEXT = context
                    PIXIV_HEADERS["Accept-Language"] = context.accept_language
                    with PIXIV_NETWORK_LOCK:
                        if isinstance(PIXIV_OPENER, BrowserTransport):
                            PIXIV_OPENER.configuration = replace(PIXIV_OPENER.configuration, language=context.accept_language)
                    try:
                        save_login_context(LIBRARY / "login-context.json", context)
                    except OSError:
                        HTTP_LOG.warning("Login succeeded; browser metadata persistence failed")
                    HTTP_LOG.info("Desktop login browser=%s backend=%s language=%s", context.browser_version, getattr(PIXIV_OPENER, "profile", "compatibility"), context.accept_language)
                return self.send_json({"ok": True, "remembered": remember})
        except SearchCancelledError:
            return self.send_json({"ok": False, "cancelled": True, "error": "已取消 Pixiv 登录"}, 409)
        except (SearchRequestConflictError, SearchRequestLimitError) as error:
            return self.send_json({"ok": False, "error": str(error)}, 409)
        except AccountError as error:
            return self.send_json({"ok": False, "error": str(error), "errorKind": error.kind},
                                  409 if error.kind == "revoked" else 403 if error.kind == "reauth" else 502)
        except ValueError:
            return self.send_json({"error": "Pixiv 会话格式无效"}, 400)
        except PIXIV_OPERATION_ERRORS as error:
            return self.send_json({"ok": False, **pixiv_error_payload("网页登录确认", error)}, 502)
        except sqlite3.Error:
            return self.send_json({"ok": False, "error": "暂时无法保存账号记录，请重试"}, 500)

    def _post_desktop_logout(self, data: dict):
        return self._post_logout(data)

    def _post_cancel_search(self, data: dict):
        try:
            found = cancel_search_request(data.get("requestId"))
        except SearchInputError as exc:
            return self.send_json({"error": str(exc)}, 400)
        return self.send_json({"ok": True, "cancelled": found})

    def _post_promote_read(self, data: dict):
        try:
            promote_read_request(data.get("requestId"))
        except SearchInputError as exc:
            return self.send_json({"error": str(exc)}, 400)
        return self.send_json({"ok": True})

    def _post_cancel_download(self, data: dict):
        request_id = data.get("requestId")
        if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,96}", request_id):
            return self.send_json({"error": "下载任务编号无效"}, 400)
        try:
            with SEARCH_SESSION_LOCKS_GUARD:
                found = DOWNLOAD_REQUESTS.cancel(request_id, workspace_scope())
        except OSError:
            return self.send_json({"error": "无法暂停下载，请重试"}, 500)
        return self.send_json({"ok": True, "cancelled": found})

    def _post_select_folder(self, data: dict):
        if not FOLDER_PICKER_LOCK.acquire(blocking=False):
            return self.send_json({"error": "已有目录选择窗口正在打开"}, 409)
        try:
            result = select_folder(str(data.get("initial") or ""))
            return self.send_json(result, 500 if result.get("error") else 200)
        finally:
            FOLDER_PICKER_LOCK.release()

    def _post_confirm_basket_pages(self, data: dict):
        try:
            WORKSPACE_STORE.confirm_basket_pages(data["scope"], data.get("id"), data.get("token"), data.get("pages"))
        except TaskConflictError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except ValueError:
            return self.send_json({"error": "采集篮页数核验参数无效"}, 400)
        return self.send_json({"ok": True})

    def _post_save_basket(self, data: dict):
        try:
            revision = WORKSPACE_STORE.save_basket(data.get("basket"), data["scope"], revision=data.get("revision"),
                                                  request_id=data.get("requestId"))
            return self.send_json({"ok": True, "revision": revision})
        except WorkspaceCapacityError as exc:
            return self.send_json({"error": str(exc), "basketCapacity": True}, 409)
        except TaskConflictError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except BasketRevisionConflict as exc:
            return self.send_json({"error": str(exc), "basketConflict": not exc.receipt_expired}, 409)
        except ValueError:
            return self.send_json({"error": "采集篮数据无效"}, 400)
        except (OSError, sqlite3.Error):
            return self.send_json({"error": "无法保存采集篮"}, 500)

    def _post_save_task(self, data: dict):
        try:
            task = WORKSPACE_STORE.apply_task_update(data)
            return self.send_json({"ok": True, "task": task})
        except TaskCapacityError as exc:
            return self.send_json({"error": str(exc), "taskCapacity": True,
                                   "ownTaskCount": exc.own_count, "otherTaskCount": exc.other_count}, 409)
        except TaskConflictError as exc:
            return self.send_json({"error": str(exc), "taskConflict": True}, 409)
        except ValueError:
            return self.send_json({"error": "未完成任务数据无效，请重新发起下载"}, 400)
        except (OSError, sqlite3.Error):
            return self.send_json({"error": "无法保存未完成任务"}, 500)

    def _post_migrate_task(self, data: dict):
        try:
            generation = AUTHORIZATION_GENERATION
            scope = data["scope"]
            task = WORKSPACE_STORE.get_task(data.get("id"), scope)
            if task is None:
                if scope != workspace_scope():
                    raise TaskConflictError("账号数据已更新，请刷新。")
                return self.send_json({"removed": True})
            if task.get("chunkPolicy"):
                return self.send_json({"task": task})
            authorized, epoch = validated_authorization()
            if generation != AUTHORIZATION_GENERATION:
                return self.send_json({"error": "Pixiv 账号状态已更改，请重新读取任务"}, 409)
            payload, status = DOWNLOAD_REQUESTS.migrate_task(
                task, scope=str(epoch) if authorized else "public", durable_scope=scope, output_root=DOWNLOADS,
            )
            return self.send_json(payload, status)
        except DownloadRequestError as exc:
            return self.send_json({"error": str(exc)}, exc.status)
        except DownloadExecutionBusy as exc:
            return self.send_json({"error": str(exc), "retryable": True}, 503)
        except TaskConflictError as exc:
            return self.send_json({"error": str(exc), "taskConflict": True}, 409)
        except ValueError:
            return self.send_json({"error": "任务迁移数据无效，请重新读取任务"}, 400)
        except (OSError, sqlite3.Error):
            return self.send_json({"error": "无法核对旧任务进度"}, 500)

    def _post_recent_search(self, data: dict):
        try:
            action = data.get("action", "remember")
            recent = WORKSPACE_STORE.change_recent(data["scope"], action, search=data.get("search"),
                                                   identities=data.get("ids"), writer=data.get("writer"), sequence=data.get("sequence"))
            return self.send_json({"ok": True, "recent": recent})
        except TaskConflictError as exc:
            return self.send_json({"error": str(exc)}, 409)
        except ValueError:
            return self.send_json({"error": "搜索条件无效"}, 400)
        except (OSError, sqlite3.Error):
            return self.send_json({"error": "最近搜索未保存"}, 500)

    def _post_delete_task(self, data: dict):
        try:
            scope = data["scope"]
            deleted, request_id = WORKSPACE_STORE.remove_task(data.get("id"), scope, revision=data.get("revision"))
        except TaskConflictError as exc:
            return self.send_json({"error": str(exc), "taskConflict": True}, 409)
        except ValueError:
            return self.send_json({"error": "任务编号无效"}, 400)
        except (OSError, sqlite3.Error):
            return self.send_json({"error": "无法移除任务"}, 500)
        payload = {"ok": True, "deleted": deleted}
        if deleted:
            DOWNLOAD_AHEAD.clear(queue=data["id"])
        if request_id is not None:
            try:
                DOWNLOAD_REQUESTS.cancel(request_id, scope)
            except OSError:
                HTTP_LOG.warning("Task removed; active download cancellation failed")
                payload["pauseWarning"] = "任务已移除，请在下载窗口暂停正在运行的批次"
        return self.send_json(payload)

    def _post_clear_history(self, data: dict):
        if data.get("confirm") is not True:
            return self.send_json({"error": "请确认清空记录（不会删除图片）"}, 400)
        try:
            DOWNLOAD_HISTORY.clear(through_id=data.get("throughId", 2**63 - 1))
        except ValueError:
            return self.send_json({"error": "下载历史已变化，请刷新后重试。"}, 400)
        except (OSError, sqlite3.Error):
            return self.send_json({"error": "无法清空下载历史"}, 500)
        return self.send_json({"ok": True})

    def _post_delete_history(self, data: dict):
        if data.get("confirm") is not True:
            return self.send_json({"error": "请确认删除记录（不会删除文件）"}, 400)
        try:
            deleted = DOWNLOAD_HISTORY.delete(data.get("ids"))
        except ValueError:
            return self.send_json({"error": "请选择有效的历史记录"}, 400)
        except (OSError, sqlite3.Error):
            return self.send_json({"error": "无法删除下载历史"}, 500)
        return self.send_json({"ok": True, "deleted": deleted})

    def _post_open_history(self, data: dict):
        try:
            file = DOWNLOAD_HISTORY.first_file(data.get("id"))
            if file is None:
                return self.send_json({"error": "这条记录已删除，请刷新历史"}, 404)
            parent = reject_reparse_components(Path(file).parent, "保存位置已变为链接")
            if not parent.is_dir():
                return self.send_json({"error": "保存文件夹已移动或删除"}, 404)
            os.startfile(parent)
            return self.send_json({"ok": True})
        except (OSError, ValueError, sqlite3.Error):
            return self.send_json({"error": "无法打开保存文件夹"}, 400)

    def _post_pixiv_batch_download(self, data: dict):
        return self._post_download(data, batch=True)

    def _post_pixiv_download(self, data: dict):
        return self._post_download(data, batch=False)

    def _post_download(self, data: dict, *, batch: bool):
        path = self.post_target.path
        probe = self.headers.get("X-MOKU-Download-Probe") == "1"
        try:
            job = nullcontext() if probe else self.server.download_job()
            with job as cancel:
                payload, status = run_download(
                    path, data, cancel=cancel, authorization=download_authorization, workspace=WORKSPACE_STORE,
                    requests=DOWNLOAD_REQUESTS, admission=DOWNLOAD_ADMISSION, output_root=DOWNLOADS,
                    execute=lambda session: execute_download(session, data, batch=batch),
                )
        except AuthorizationRevokedError as exc:
            payload, status = {"error": str(exc)}, 403
        except SearchCancelledError:
            payload, status = {"error": "下载已暂停，重新打开后可继续", "retryable": True}, 503
        except TaskConflictError as exc:
            payload, status = {"error": str(exc), "taskConflict": True}, 409
        except DownloadRequestError as exc:
            payload, status = {"error": str(exc), "requestIdConflict": exc.status == 409}, exc.status
        except DownloadExecutionBusy as exc:
            payload, status = {"error": str(exc), "retryable": True}, 503
        except (TypeError, ValueError) as exc:
            payload, status = {"error": "下载请求格式无效"}, 400
        except (OSError, sqlite3.Error):
            payload, status = {"error": "无法读取下载任务"}, 500
        return self.send_json(payload, status)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8765"))
    proxy = refresh_network_opener()
    print(f"Pixiv Tag Gallery: http://127.0.0.1:{port}")
    print(f"Downloads: {DOWNLOADS}")
    print(f"Pixiv network: {proxy or 'direct/TUN'}")
    LocalThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()
