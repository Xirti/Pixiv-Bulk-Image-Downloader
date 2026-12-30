# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
"""Short-lived image permissions and visibility revisions shared by artwork details."""
from __future__ import annotations

from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
import hmac
from itertools import islice
import json
import secrets
import threading
import time
import urllib.parse
import weakref

from moku.pixiv_adapter import ArtworkVisibilityError, PixivPolicyError, RESTRICTED_CONTENT, image_proxy_url, is_allowed_pixiv_url
from moku.gallery.sessions import AuthorizationRevokedError

MAX_PIXIV_CACHE_ITEMS = 256


@dataclass
class DetailPublication:
    last_started: int = 0
    published: int = 0
    last_denial: int = 0
    audience: tuple[str, bool] | None = None

    def __deepcopy__(self, _memo):
        # Copied detail snapshots still share the artwork's revocation state.
        return self

    def check_visible(self, revision: int):
        if revision < self.last_denial:
            raise ArtworkVisibilityError("作品可见性已更新，请重新打开作品")


class ArtworkResources:
    """Always take the account guard before the media lock, never the reverse."""

    def __init__(self, guard, check_authorization):
        self.guard = guard
        self.check_authorization = check_authorization
        self.lock = threading.RLock()
        self.max_tokens = 4096
        self.tokens: dict[str, tuple] = {}
        self._search_tokens: dict[tuple, str] = {}
        self._next_expiry = float("inf")
        self._source_key = secrets.token_bytes(32)
        self.details = OrderedDict()
        # Retained lists can outlive a detail and its last-issued permissions.
        self.publications = weakref.WeakValueDictionary()
        self.withdrawals: OrderedDict[str, DetailPublication] = OrderedDict()

    def clear(self, *, account_only=False):
        with self.lock:
            self.details.clear()
            self.withdrawals.clear()
            self.publications.clear()
            if account_only:
                for token, row in list(self.tokens.items()):
                    if len(row) >= 4 and row[3] in RESTRICTED_CONTENT | {"account"}:
                        self._discard_locked(token)
            else:
                self.tokens.clear()
                self._search_tokens.clear()
                self._next_expiry = float("inf")

    def claim(self, artwork_id: str):
        with self.lock:
            owner = self.publications.setdefault(artwork_id, DetailPublication())
            owner.last_started += 1
            return owner, owner.last_started

    def withdraw(self, artwork_id: str, publication: tuple[DetailPublication, int], *, audience=None):
        owner, revision = publication
        with self.lock:
            if revision < owner.published:
                return
            owner.published = revision
            if audience is not None and audience == owner.audience:
                return
            owner.last_denial = revision
            owner.audience = audience
            self.withdrawals[artwork_id] = owner
            self.withdrawals.move_to_end(artwork_id)
            if len(self.withdrawals) > self.max_tokens:
                self.withdrawals.popitem(last=False)
            self.details.pop(artwork_id, None)
            for token in [token for token, row in self.tokens.items() if row[1] == artwork_id]:
                self._discard_locked(token)

    def store(self, detail):
        item, publication = detail.item, detail.publication
        artwork_id = str(item.get("id") or "")
        if not artwork_id.isdigit():
            raise PixivPolicyError("无效作品 ID")
        with self.lock:
            if publication is not None:
                owner, revision = publication
                if revision < owner.published:
                    return detail
                owner.published = revision
                owner.audience = (item["restriction"], bool(item.get("loginOnly")))
            self.details.pop(artwork_id, None)
            self.details[artwork_id] = detail
            while len(self.details) > MAX_PIXIV_CACHE_ITEMS:
                self.details.popitem(last=False)
        return detail

    def cached(self, artwork_id: str, *, authorization_epoch: int | None = None):
        with self.lock:
            detail = self.details.get(artwork_id)
            if detail is not None:
                if detail.authorization_epoch is not None and detail.authorization_epoch != authorization_epoch:
                    return None
                self.details.move_to_end(artwork_id)
            return detail

    def current(self, item: dict, *, require_thumb: bool = True) -> bool:
        artwork_id = str(item.get("id") or "")
        pages = item.get("pageImages")
        thumb = str(item.get("thumb") or "")
        if not artwork_id.isdigit() or not isinstance(pages, list) or not pages:
            return False
        if require_thumb and not thumb:
            return False
        proxy_urls = [thumb] if require_thumb else []
        for page in pages:
            if not isinstance(page, dict):
                return False
            # Ugoira pages carry no original still image; empty slots hold no token.
            proxy_urls.extend(
                url for url in (
                    str(page.get(quality) or "")
                    for quality in ("regular", "original")
                ) if url
            )
        current = time.monotonic()
        with self.lock:
            for proxy_url in proxy_urls:
                token = urllib.parse.parse_qs(
                    urllib.parse.urlsplit(proxy_url).query
                ).get("token", [""])[0]
                approved = self.tokens.get(token)
                if not approved or approved[0] < current or str(approved[1]) != artwork_id:
                    return False
        return True

    def _discard_locked(self, token):
        row = self.tokens.pop(token, None)
        if row and len(row) >= 6:
            del self._search_tokens[row[1:]]

    def _prune_locked(self, current: float) -> None:
        # Reuse changes eviction order, never expiry. Skip the full scan until
        # the first possible deadline, even if that grant has since been revoked.
        if current > self._next_expiry:
            self._next_expiry = float("inf")
            for token, row in list(self.tokens.items()):
                if row[0] < current:
                    self._discard_locked(token)
                else:
                    self._next_expiry = min(self._next_expiry, row[0])
        self._cap_locked()

    def _cap_locked(self) -> None:
        overflow = len(self.tokens) - self.max_tokens
        if overflow > 0:
            for token in tuple(islice(self.tokens, overflow)):
                self._discard_locked(token)

    def prune(self, now: float | None = None) -> None:
        current = time.monotonic() if now is None else float(now)
        with self.lock:
            self._prune_locked(current)

    def prune_search(self, session_key: tuple | None = None) -> None:
        with self.lock:
            for grant, token in list(self._search_tokens.items()):
                if session_key is None or grant[3] == session_key:
                    self._discard_locked(token)

    @staticmethod
    def cache_control(row: tuple) -> str:
        if len(row) >= 4 and row[3] in RESTRICTED_CONTENT | {"account"}:
            return "no-store"
        return "no-store" if len(row) >= 6 else "private,max-age=3600"

    def check_token(self, row: tuple) -> None:
        if len(row) < 4 or row[3] not in RESTRICTED_CONTENT | {"account"}:
            return
        epoch = row[6] if len(row) >= 7 else (row[4] if len(row) == 5 else None)
        if type(epoch) is not int:
            raise AuthorizationRevokedError("限制级图片授权已失效")
        self.check_authorization(epoch)

    def authorize(
        self, proxy_url: str, artwork_id: str, restriction: str = "safe", *,
        search_session: tuple | None = None, search_page: int | None = None,
        authorization_epoch: int | None = None,
    ) -> str:
        return self.authorize_batch([(
            proxy_url,
            artwork_id,
            restriction,
            search_session,
            search_page,
            authorization_epoch,
        )])[0]

    def authorize_batch(self, entries: list[tuple]) -> list[str]:
        if not entries:
            return []
        if len(entries) > self.max_tokens:
            raise PixivPolicyError("图片授权数量超出上限")
        prepared = []
        epochs = set()
        for (
            proxy_url,
            artwork_id,
            restriction,
            search_session,
            search_page,
            authorization_epoch,
        ) in entries:
            remote_url = urllib.parse.parse_qs(
                urllib.parse.urlsplit(str(proxy_url)).query
            ).get("url", [""])[0]
            if not is_allowed_pixiv_url(remote_url, image_only=True):
                raise PixivPolicyError("invalid approved image")
            if restriction not in RESTRICTED_CONTENT | {"safe", "account"}:
                raise PixivPolicyError("invalid image restriction")
            grant = (artwork_id, remote_url, restriction)
            if search_session is not None and search_page is not None:
                grant += (search_session, max(1, int(search_page)))
            scope = None
            if restriction in RESTRICTED_CONTENT | {"account"}:
                if type(authorization_epoch) is not int:
                    raise AuthorizationRevokedError("限制级图片授权已失效")
                scope = authorization_epoch
                epochs.add(scope)
                grant += (scope,)
            # Keep the CDN URL private. Renewing a capability for the same source
            # and authorization scope produces the same cache identity.
            identity = json.dumps((artwork_id, remote_url, restriction, scope)).encode("utf-8")
            version = hmac.digest(self._source_key, identity, "sha256").hex()
            prepared.append((grant, version))
        capabilities = []
        with self.guard:
            for epoch in epochs:
                self.check_authorization(epoch)
            with self.lock:
                now = time.monotonic()
                self._prune_locked(now)
                expires = now + 3600
                self._next_expiry = min(self._next_expiry, expires)
                for grant, version in prepared:
                    # A cancelled detail owns its grants. Only list thumbnails
                    # have a session and page, and may share a token.
                    reusable = len(grant) >= 5
                    token = self._search_tokens.get(grant) if reusable else None
                    if token is None:
                        token = secrets.token_urlsafe(24)
                        self.tokens[token] = (expires, *grant)
                        if reusable:
                            self._search_tokens[grant] = token
                    else:
                        self.tokens[token] = self.tokens.pop(token)
                    # Both fields are generated here as URL-safe ASCII.
                    capabilities.append(f"/api/pixiv/image?token={token}&source={version}")
                self._cap_locked()
        return capabilities

    def _assign(self, fields: list[tuple[dict, str, tuple]]) -> None:
        urls = self.authorize_batch([entry for _, _, entry in fields])
        for (target, key, _), url in zip(fields, urls, strict=True):
            target[key] = url

    def authorize_works(
        self, items: list[dict], *, search_session: tuple | None = None, search_page: int | None = None,
        authorization_epoch: int | None = None, account_bound: bool = False, verified_detail: bool = False,
    ) -> None:
        fields = []
        with self.guard:
            for item in items:
                artwork_id = str(item["id"])
                rating, login_only = item.get("restriction") or "safe", bool(item.get("loginOnly"))
                owner = self.publications.get(artwork_id)
                if not verified_detail and owner is not None and owner.last_denial and owner.audience != (rating, login_only):
                    if authorization_epoch is not None and owner.audience == (rating, True):
                        item["loginOnly"] = login_only = True
                    else:
                        item["thumb"] = ""
                        item.pop("pageImages", None)
                        continue
                restriction = "account" if account_bound or login_only else rating
                if item.get("thumb"):
                    fields.append((item, "thumb", (
                        item["thumb"], artwork_id, restriction, search_session, search_page, authorization_epoch,
                    )))
                for page in item.get("pageImages") or []:
                    for key in ("regular", "original"):
                        if page.get(key):
                            fields.append((page, key, (page[key], artwork_id, restriction, None, None, authorization_epoch)))
            self._assign(fields)

    def authorize_profiles(self, profiles, keys, *, id_key, id_prefix, restriction="safe", authorization_epoch=None):
        fields = []
        for profile in profiles:
            for key in keys:
                if url := profile.get(key):
                    proxy = image_proxy_url(url)
                    fields.append((profile, key, (proxy, id_prefix + profile[id_key], restriction, None, None, authorization_epoch)))
        self._assign(fields)

    def revoke(self, item: dict) -> None:
        tokens: set[str] = set()
        candidates = [item.get("thumb")]
        for page in item.get("pageImages") or []:
            if isinstance(page, dict):
                candidates.extend((page.get("regular"), page.get("original")))
        for proxy_url in candidates:
            token = urllib.parse.parse_qs(
                urllib.parse.urlsplit(str(proxy_url or "")).query
            ).get("token", [""])[0]
            if token:
                tokens.add(token)
        with self.lock:
            for token in tokens:
                self._discard_locked(token)

    def lookup(self, token):
        with self.lock:
            approved = self.tokens.get(token)
            if not approved or approved[0] < time.monotonic():
                self._discard_locked(token)
                return None
        # Checking a session can revoke all its permissions. Release the media
        # lock first and remove a denied token only if it is still the same one.
        try:
            self.check_token(approved)
        except AuthorizationRevokedError:
            with self.lock:
                if self.tokens.get(token) == approved:
                    self._discard_locked(token)
            return None
        return approved

    @contextmanager
    def publication(self, token, approved):
        with self.lock:
            if self.tokens.get(token) != approved or approved[0] < time.monotonic():
                raise AuthorizationRevokedError("图片授权已失效")
            yield
