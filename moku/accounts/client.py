"""Pixiv App account credentials, native vault and guarded token refresh."""
from contextlib import nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
import ctypes
import hashlib
import json
import math
import os
import re
import threading
import time
from urllib.parse import urlencode

from curl_cffi.requests.exceptions import RequestException
from moku.network.browser_transport import AsyncCurlPool, TransportClosedError
from moku.accounts.auth_store import CREDENTIALW, CRED_TYPE_GENERIC, CRED_PERSIST_LOCAL_MACHINE, ERROR_NOT_FOUND, advapi32, persistent_session_disabled
from moku.network.coordinator import RequestCoordinator, REQUEST_PRIORITY, authentication_recovery, checked_lock
from moku.network.budget import SharedRequestBudget
from moku.pixiv_adapter import PixivPolicyError
from runtime_identity import current_user_sid, named_mutex


ACCOUNT_REQUEST_CHECK=ContextVar("account_request_check",default=lambda:None)
ACCOUNT_SHARED_CHECK=ContextVar("account_shared_check",default=None)
ACCOUNT_WRITE_PREFLIGHT = ContextVar("account_write_preflight", default=lambda **_: None)

class AccountError(PixivPolicyError):
    def __init__(self, kind, message):
        self.kind = kind
        super().__init__(message)


@dataclass(frozen=True)
class Tokens:
    access: str = field(repr=False)
    refresh: str = field(repr=False)
    expires: float
    uid: str
    name: str

    @classmethod
    def from_response(cls, raw, previous=None, now=None):
        if not isinstance(raw, dict):
            raise AccountError("invalid_data", "Pixiv 登录响应格式异常")
        access = raw.get("access_token")
        refresh = raw["refresh_token"] if "refresh_token" in raw else previous.refresh if previous else None
        duration = raw.get("expires_in")
        user = raw.get("user")
        uid = str(user.get("id", "")) if isinstance(user, dict) else previous.uid if previous else ""
        name = str(user.get("name", ""))[:80] if isinstance(user, dict) else previous.name if previous else ""
        if (not isinstance(access, str) or not access or not access.isascii() or len(access) > 4096
                or not isinstance(refresh, str) or not refresh or not refresh.isascii() or len(refresh) > 4096
                or any(char.isspace() for char in access + refresh)
                or type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0
                or not re.fullmatch(r"[0-9]{1,30}", uid)):
            raise AccountError("invalid_data", "Pixiv 返回的授权信息不完整，请重新授权。")
        if previous and uid != previous.uid:
            raise AccountError("identity_mismatch", "Pixiv 返回了另一个账号，已保留原账号的授权。")
        return cls(access, refresh, (time.time() if now is None else now) + duration, uid, name)


class CredentialVault:
    TARGET = "MOKU.Pixiv.AppOAuth"
    LEGACY_TARGET = TARGET + ".Development"

    def __init__(self, target=None):
        self.target = target or os.environ.get("MOKU_APP_CREDENTIAL_TARGET") or self.TARGET
        self._legacy_tokens = None
        self.disabled = persistent_session_disabled() and target is None and not os.environ.get("MOKU_APP_CREDENTIAL_TARGET")

    def refresh_guard(self, check):
        scope = current_user_sid() + "\0" + self.target.casefold()
        name = "Global\\MOKU.AppRefresh." + hashlib.sha256(scope.encode()).hexdigest()[:32]
        return named_mutex(name, check=check)

    def read(self):
        if self.disabled:
            return None
        value = self._read_target(self.target)
        if value is None and self.target == self.TARGET:
            value = self._read_target(self.LEGACY_TARGET)
            self._legacy_tokens = value
        return value

    def _read_target(self, target):
        pointer = ctypes.POINTER(CREDENTIALW)()
        if not advapi32.CredReadW(target, CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
            if ctypes.get_last_error() == ERROR_NOT_FOUND:
                return None
            raise ctypes.WinError()
        try:
            credential = pointer.contents
            raw = ctypes.string_at(credential.CredentialBlob, credential.CredentialBlobSize)
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeError, ValueError) as error:
            raise AccountError("invalid_credential", "无法读取已保存的授权信息，请重新授权。") from error
        finally:
            advapi32.CredFree(pointer)
        if not isinstance(data, dict) or data.get("schema") != 1:
            raise AccountError("invalid_credential", "无法使用旧版授权信息，请重新授权。")
        values = [data.get(key) for key in ("access", "refresh", "expires", "uid", "name")]
        access, refresh, expires, uid, name = values
        if (not isinstance(access, str) or not access or not access.isascii() or len(access) > 4096
                or not isinstance(refresh, str) or not refresh or not refresh.isascii() or len(refresh) > 4096
                or any(char.isspace() for char in access + refresh)
                or type(expires) not in (int, float) or not math.isfinite(expires) or expires < 0
                or not isinstance(uid, str) or not re.fullmatch(r"[0-9]{1,30}", uid)
                or not isinstance(name, str) or len(name) > 80):
            raise AccountError("invalid_credential", "已保存的授权信息已损坏，请重新授权。")
        return Tokens(access, refresh, expires, uid, name)

    def save(self, tokens):
        if self.disabled:
            raise AccountError("isolated", "当前隔离运行禁止保存账号凭据")
        raw = json.dumps({"schema": 1, "access": tokens.access, "refresh": tokens.refresh,
                          "expires": tokens.expires, "uid": tokens.uid, "name": tokens.name}, ensure_ascii=False).encode("utf-8")
        if len(raw) > 2560:
            raise AccountError("credential_capacity", "授权信息超出了 Windows 的存储限制，未能保存。")
        blob = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        credential = CREDENTIALW(Type=CRED_TYPE_GENERIC, TargetName=self.target, CredentialBlobSize=len(raw),
                                CredentialBlob=blob, Persist=CRED_PERSIST_LOCAL_MACHINE, UserName="MOKU Pixiv App account")
        if not advapi32.CredWriteW(ctypes.byref(credential), 0):
            raise ctypes.WinError()

    def promote(self, tokens):
        if self._legacy_tokens is None:
            return
        current = self._read_target(self.target)
        if current is not None and current != tokens:
            raise AccountError("revoked", "授权信息已更新，请重新打开「我的账号」。")
        if self._read_target(self.LEGACY_TARGET) != self._legacy_tokens:
            self._legacy_tokens = None
            return
        if current is None:
            self.save(tokens)
        if not advapi32.CredDeleteW(self.LEGACY_TARGET, CRED_TYPE_GENERIC, 0) and ctypes.get_last_error() != ERROR_NOT_FOUND:
            raise ctypes.WinError()
        self._legacy_tokens = None

    def delete(self):
        if self.disabled:
            return
        targets = [self.target]
        if self.target == self.TARGET:
            targets.append(self.LEGACY_TARGET)
        for target in targets:
            if not advapi32.CredDeleteW(target, CRED_TYPE_GENERIC, 0) and ctypes.get_last_error() != ERROR_NOT_FOUND:
                raise ctypes.WinError()


class AppTransport:
    HEADERS = {"Accept": "application/json", "App-OS": "android", "App-OS-Version": "14",
               "App-Version": "6.0.0", "User-Agent": "PixivAndroidApp/6.0.0 (Android 14)", "Accept-Language": "zh-cn"}

    def __init__(self, settings_path, proxy="", coordinator=None):
        self.coordinator = coordinator or RequestCoordinator(settings_path, shared=SharedRequestBudget())
        self.proxy = proxy
        self._pool = AsyncCurlPool(name="moku-app-network", impersonate="chrome152", max_clients=2,
            trust_env=False, allow_redirects=False, retry=0)

    def request(self, method, path, *, bearer=None, form=None, check=lambda: None, on_send=None):
        token_request = path == "/auth/token"
        if method not in {"GET", "POST"} or not path.startswith("/") or path.startswith("//") or "#" in path:
            raise ValueError("unsupported_app_request")
        url = ("https://oauth.secure.pixiv.net" if token_request else "https://app-api.pixiv.net") + path
        if token_request and (method != "POST" or bearer):
            raise ValueError("invalid_token_request")
        headers = dict(self.HEADERS)
        if bearer:
            headers["Authorization"] = "Bearer " + bearer
        chunks = []
        received = 0
        callback_error = None

        def consume(chunk):
            nonlocal received, callback_error
            try:
                check()
                received += len(chunk)
                if received > 4 * 1024 * 1024:
                    raise AccountError("response_size", "Pixiv 账号响应过大")
                chunks.append(chunk)
                return len(chunk)
            except Exception as error:
                callback_error = error
                return 0

        preflight = ACCOUNT_WRITE_PREFLIGHT.get() if method == "POST" and not token_request else None

        def send(session):
            if preflight is not None:
                preflight()
            if on_send is not None:
                on_send()
            return session.request(method, url, headers=headers, data=form, proxy=proxy or None,
                                   timeout=20, allow_redirects=False, discard_cookies=True, content_callback=consume)

        check()
        priority=0 if token_request else REQUEST_PRIORITY.get()
        with self.coordinator.slot(False, check, priority=priority):
            for attempt in range(2 if method=="GET" else 1):
                self.coordinator.before_send(False, check, priority=priority, activity="search")
                proxy = self.proxy() if callable(self.proxy) else self.proxy
                chunks.clear()
                received = 0
                callback_error = None
                try:
                    response = self._pool.perform(send, check=check, deadline=time.monotonic()+20)
                    break
                except TransportClosedError as error:
                    raise AccountError("closed", "账号连接已关闭，请重新打开程序") from error
                except RequestException as error:
                    if callback_error is not None:
                        raise callback_error from error
                    check()
                    self.coordinator.failure()
                    if method=="GET" and attempt==0 and int(getattr(error,"code",0)) in {5,6,7,18,28,35,52,55,56}:
                        continue
                    raise AccountError("network", "暂时无法连接 Pixiv，已保留原有授权。请稍后重试。") from error
            if callback_error is not None:
                raise callback_error
        check()
        if response.status_code == 429:
            raise self.coordinator.limit(response.headers.get("Retry-After"))
        if method == "GET" and response.status_code in (404, 410):
            raise AccountError("not_found", "Pixiv 未找到此资源")
        if not response.headers.get("Content-Type", "").startswith("application/json"):
            raise AccountError("verification" if response.status_code in (400, 403) else "invalid_data",
                               "Pixiv 要求网页验证或拒绝本次请求，请在官方页面处理" if response.status_code in (400, 403) else "Pixiv 返回了非 JSON 账号数据")
        try:
            data = json.loads(b"".join(chunks))
        except (UnicodeError, ValueError) as error:
            raise AccountError("invalid_data", "Pixiv 账号响应无法解析") from error
        if not isinstance(data, dict):
            raise AccountError("invalid_data", "Pixiv 账号响应结构异常")
        if response.status_code >= 400 or data.get("error") or data.get("has_error"):
            error = data.get("error")
            if response.status_code == 401 or error == "invalid_grant":
                raise AccountError("reauth", "Pixiv 授权已失效，请在「我的账号」中重新授权。")
            raise AccountError("rejected", f"Pixiv 拒绝本次操作（HTTP {response.status_code}），未自动改为公开")
        self.coordinator.success()
        return data

    def close(self):
        self._pool.close()


class AppAccount:
    def __init__(self, vault, transport, client_config, clock=time.time, *, credential_publication=nullcontext,
                 login_publication=nullcontext, credentials_revoked=False, refresh_guard=lambda check: nullcontext()):
        self.vault, self.transport, self.client_config, self.clock = vault, transport, client_config, clock
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._operations = threading.Lock()
        self._epoch = 0
        self._credentials_revoked = credentials_revoked
        self._tokens = None if credentials_revoked else vault.read()
        self._refresh_error = ""
        self._reauth_required = False
        self._credential_publication = credential_publication
        self._login_publication = login_publication
        self._refresh_guard = refresh_guard

    def snapshot(self):
        with self._lock:
            tokens = self._tokens
            return {"connected": tokens is not None, "name": tokens.name if tokens else "",
                    "uid": tokens.uid if tokens else "", "saved": tokens is not None,
                    "expiresIn": max(0, round(tokens.expires - self.clock())) if tokens else 0,
                    "refreshError": self._refresh_error, "generation": self._epoch, "needsAuthorization": self._reauth_required}

    def _check(self, epoch):
        with self._lock:
            if epoch != self._epoch:
                raise AccountError("revoked", "账号状态已改变，请重新操作")

    def _check_persisted(self, epoch):
        self._check(epoch)
        if not self._credentials_revoked:
            saved = self.vault.read()
            if saved != self._tokens:
                self._adopt_tokens(saved)
                raise AccountError("revoked", "授权信息已更新，请重新打开「我的账号」。")

    def _adopt_tokens(self, tokens):
        self._epoch += 1
        self._tokens = tokens
        self._refresh_error = ""
        self._reauth_required = False

    def _commit(self, tokens, epoch, *, login=False):
        with self._credential_publication(), self._lock:
            self._check_persisted(epoch)
            if login:
                with self._login_publication():
                    self.vault.save(tokens)
                self._credentials_revoked = False
                self._adopt_tokens(tokens)
            else:
                self.vault.save(tokens)
                self._tokens = tokens
                self._refresh_error = ""
                self._reauth_required = False

    def connect(self, code, verifier, expected_uid=None, epoch=None):
        with self._lock:
            epoch = self._epoch if epoch is None else epoch
        self._check(epoch)
        with authentication_recovery(self.transport.coordinator):
            raw = self.transport.request("POST", "/auth/token", form={**self.client_config,
                "grant_type": "authorization_code", "code": code, "code_verifier": verifier,
                "redirect_uri": "https://app-api.pixiv.net/web/v1/users/auth/pixiv/callback", "include_policy": "true"},
                check=lambda: self._check(epoch))
            tokens = Tokens.from_response(raw, now=self.clock())
            if expected_uid and tokens.uid != expected_uid:
                raise AccountError("identity_mismatch", "授权账号与当前网页账号不同，本次未保存，请使用同一账号")
            detail = self.transport.request("GET", "/v1/user/detail?" + urlencode({"user_id": tokens.uid, "filter": "for_android"}),
                                            bearer=tokens.access, check=lambda: self._check(epoch))
        user = detail.get("user")
        if not isinstance(user, dict) or str(user.get("id")) != tokens.uid:
            raise AccountError("identity_mismatch", "App API 未确认相同账号，本次未保存")
        self._commit(tokens, epoch, login=True)
        self.transport.coordinator.session_connected()
        return self.snapshot()

    def access(self, force=False, *, rejected=None, expected_epoch=None, check=None):
        check = check if check is not None else ACCOUNT_REQUEST_CHECK.get()
        check()
        with self._lock:
            if expected_epoch is not None:
                self._check(expected_epoch)
            tokens, epoch = self._tokens, self._epoch
            if tokens is None or self._reauth_required:
                raise AccountError("reauth", "请先连接 Pixiv 账号")
            if not force and tokens.expires - self.clock() > 300:
                return tokens, epoch
        def current():
            self._check(epoch)
            check()

        with checked_lock(self._refresh_lock, current), self._refresh_guard(current):
            with self._credential_publication(), self._lock:
                self._check_persisted(epoch)
                tokens = self._tokens
                # Another request may already have replaced the rejected token.
                if rejected is not None and tokens is not rejected and tokens.expires > self.clock():
                    return tokens, epoch
                if not force and tokens.expires - self.clock() > 300:
                    return tokens, epoch
            sent = False
            reader_failure = None
            handoff_lock = threading.Lock()
            def refresh_current():
                nonlocal reader_failure
                self._check(epoch)
                with handoff_lock:
                    owned = sent
                if owned:
                    return
                try:
                    check()
                except Exception as error:
                    with handoff_lock:
                        if not sent:
                            reader_failure = error
                            raise
                    # Sending won the handoff while this reader check ran.
                    self._check(epoch)

            def refresh_sent():
                nonlocal sent
                refresh_current()
                with handoff_lock:
                    if reader_failure is not None:
                        raise reader_failure
                    sent = True

            try:
                raw = self.transport.request("POST", "/auth/token", form={**self.client_config,
                    "grant_type": "refresh_token", "refresh_token": tokens.refresh, "include_policy": "true"},
                    check=refresh_current, on_send=refresh_sent)
                updated = Tokens.from_response(raw, previous=tokens, now=self.clock())
                self._check(epoch)
                self._commit(updated, epoch)
                current()
                return updated, epoch
            except Exception as error:
                # The caller's check may acquire the outer authorization lock.
                # Never call it while holding the account's internal lock.
                if sent and isinstance(error, AccountError) and error.kind == "reauth":
                    self._check(epoch)
                else:
                    current()
                with self._credential_publication(), self._lock:
                    self._check_persisted(epoch)
                    self._refresh_error = str(error) if isinstance(error, AccountError) else "刷新暂时失败，请稍后重试"
                    if isinstance(error, AccountError) and error.kind == "reauth":
                        self._reauth_required = True
                        self._epoch += 1
                    if not force and tokens.expires > self.clock() and not (isinstance(error, AccountError) and error.kind == "reauth"):
                        return tokens, epoch
                raise

    def request(self, method, path, *, form=None, expected_epoch=None, check=None):
        check=check or ACCOUNT_REQUEST_CHECK.get()
        check()
        tokens, epoch = self.access(expected_epoch=expected_epoch, check=check)
        if expected_epoch is not None:
            self._check(expected_epoch)
            if epoch != expected_epoch:
                raise AccountError("revoked", "账号状态已改变，请重新操作")
        def current():
            self._check(epoch)
            check()
        try:
            return self.transport.request(method, path, form=form, bearer=tokens.access, check=current)
        except AccountError as error:
            if error.kind!="reauth":raise
            if method=="GET":
                tokens, epoch = self.access(force=True, rejected=tokens, expected_epoch=epoch, check=check)
                try:
                    return self.transport.request(method,path,form=form,bearer=tokens.access,check=current)
                except AccountError as retry:
                    if retry.kind!="reauth":raise
            with self._credential_publication(), self._lock:
                self._check_persisted(epoch)
                if self._tokens is not tokens:
                    raise AccountError("unconfirmed", "登录状态已更改。请先确认上一次操作是否成功，再决定是否重试。")
                self._reauth_required=True
                self._epoch += 1
                self._refresh_error="Pixiv 登录已失效，请重新授权"
            raise AccountError("reauth","Pixiv 登录已失效，请重新授权")

    def verify(self, force_refresh=False):
        tokens, epoch = self.access(force_refresh)
        raw = self.transport.request("GET", "/v1/user/detail?" + urlencode({"user_id": tokens.uid, "filter": "for_android"}),
                                     bearer=tokens.access, check=lambda: self._check(epoch))
        user = raw.get("user")
        if not isinstance(user, dict) or str(user.get("id")) != tokens.uid:
            raise AccountError("identity_mismatch", "返回的资料与当前登录的账号不符")
        return {**self.snapshot(), "identityVerified": True, "refreshRequested": force_refresh}

    def promote_verified(self, epoch):
        with self._credential_publication(), self._lock:
            self._check_persisted(epoch)
            if self._tokens:
                self.vault.promote(self._tokens)

    def fence(self):
        with self._lock:
            self._epoch += 1

    def adopt_credentials(self):
        with self._lock:
            self._adopt_tokens(self.vault.read())
            self._credentials_revoked = False

    def forget_credentials(self):
        with self._lock:
            self._credentials_revoked = True
            self._adopt_tokens(None)

    def logout(self):
        with self._lock:
            self.forget_credentials()
            self.vault.delete()
