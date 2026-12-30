# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
from __future__ import annotations

import json
import logging
import os
import re
import secrets
from concurrent.futures import Future
from contextlib import contextmanager
import threading
import time
import urllib.error
import urllib.request
from email.utils import parsedate_to_datetime
from http.client import HTTPException
from http.cookies import SimpleCookie
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import webview

from moku.desktop.pixiv_login import LOGIN, select_session_cookie, session_cookie_metadata
from moku.network.config import normalize_loopback_proxy
from version import __version__
from moku.lookup.results import web_link


LOG = logging.getLogger("moku.desktop")


class DesktopLoginCancelled(RuntimeError):
    pass


def desktop_auth_request(
    backend_url: str,
    capability: str,
    action: str,
    payload: dict,
    *,
    timeout: float = 8.0,
) -> dict:
    """Send account material directly from the native host to its backend."""
    try:
        parsed = urlsplit(str(backend_url or ""))
        port = parsed.port
    except ValueError:
        return {"ok": False, "error": "桌面后端地址无效"}
    if (
        parsed.scheme != "http"
        or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}
        or not port
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path not in {"", "/"}
    ):
        return {"ok": False, "error": "桌面后端地址无效"}
    secret = str(capability or "")
    if not 24 <= len(secret) <= 256 or not secret.isascii():
        return {"ok": False, "error": "桌面认证能力不可用"}
    route = {
        "session": "api/desktop/auth/session",
        "cancel-login": "api/desktop/auth/cancel",
        "logout": "api/desktop/auth/logout",
        "context": "api/desktop/auth/context",
        "app-connect": "api/desktop/auth/app-connect",
        "app-cancel": "api/desktop/auth/app-cancel",
        "official-context": "api/desktop/auth/official-context",
        "update-restart": "api/desktop/update-restart",
    }.get(str(action))
    if route is None:
        return {"ok": False, "error": "桌面认证操作无效"}
    raw = json.dumps(payload, ensure_ascii=True).encode("utf-8")
    request = urllib.request.Request(
        str(backend_url).rstrip("/") + "/" + route,
        data=raw,
        headers={
            "Content-Type": "application/json",
            "X-MOKU-Desktop-Capability": secret,
        },
        method="POST",
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    uncertain = {"confirmationRequired": True} if action in {"session", "update-restart"} else {}
    try:
        try:
            response = opener.open(request, timeout=120.0 if action == "update-restart" else 30.0 if action in {"app-connect", "session"} else max(1.0, min(float(timeout), 15.0)))
        except urllib.error.HTTPError as error:
            response = error
        with response:
            response_raw = response.read(65537)
    except (OSError, ValueError, HTTPException):
        return {"ok": False, "error": "无法连接 MOKU 本机后端", **uncertain}
    if len(response_raw) > 65536:
        return {"ok": False, "error": "MOKU 本机后端响应过大", **uncertain}
    try:
        result = json.loads(response_raw)
    except (UnicodeError, json.JSONDecodeError):
        return {"ok": False, "error": "MOKU 本机后端响应无效", **uncertain}
    if not isinstance(result, dict):
        return {"ok": False, "error": "MOKU 本机后端响应无效", **uncertain}
    return result


def is_completed_pixiv_login_url(url: str) -> bool:
    try:
        parsed = urlsplit(str(url or ""))
    except ValueError:
        return False
    path = parsed.path.lower().rstrip("/")
    return (
        parsed.scheme == "https"
        and parsed.hostname == "www.pixiv.net"
        and path not in {"/login.php", "/login"}
    )


def desktop_cookie_rows(cookie_containers: list[SimpleCookie]) -> list[dict]:
    """Convert pywebview's SimpleCookie containers into strict Pixiv cookie rows."""
    rows: list[dict] = []
    for container in cookie_containers or []:
        if not isinstance(container, SimpleCookie):
            continue
        for name, morsel in container.items():
            expires_raw = str(morsel["expires"] or "")
            try:
                if " 0001 " in expires_raw:
                    expires = 0.0
                else:
                    expires = parsedate_to_datetime(expires_raw).timestamp()
            except (TypeError, ValueError, OverflowError, OSError):
                expires = 0.0
            rows.append({
                "name": str(name),
                "value": str(morsel.value),
                "domain": str(morsel["domain"] or ""),
                "path": str(morsel["path"] or ""),
                "expires": expires,
                "secure": bool(morsel["secure"]),
                "httpOnly": bool(morsel["httponly"]),
            })
    return rows


class DesktopApi:
    def __init__(
        self,
        *,
        window_factory: Callable = webview.create_window,
        poll_interval: float = 0.6,
        timeout: float = 600.0,
        backend_url: str = "",
        desktop_auth_token: str = "",
        auth_request: Callable | None = None,
        proxy_override: str = "",
    ) -> None:
        self._window = None
        self._proxy_override = proxy_override
        self._window_factory = window_factory
        self.poll_interval = max(0.0, float(poll_interval))
        self.timeout = max(0.01, float(timeout))
        self._login_lock = threading.Lock()
        self._exit_lock = threading.Lock()
        self._exit_state = "open"
        self._backend_url = str(backend_url or "")
        self._desktop_auth_token = str(desktop_auth_token or "")
        self._auth_request = auth_request or (
            lambda action, payload: desktop_auth_request(
                self._backend_url,
                self._desktop_auth_token,
                action,
                payload,
            )
        )

    def restart_update(self) -> dict:
        if len(webview.windows) > 1:
            return {"ok": False, "error": "请先关闭登录与官网窗口"}
        with self._exit_lock:
            if self._exit_state == "checking":
                return {"ok": False, "error": "正在准备退出，请稍候"}
            self._exit_state = "checking"
        result = desktop_auth_request(self._backend_url, self._desktop_auth_token, "update-restart", {})
        with self._exit_lock:
            self._exit_state = "approved" if result.get("ok") is True else "open"
        return result

    def _on_closing(self):
        with self._exit_lock:
            if self._exit_state == "approved" or not self._window.events.loaded.is_set():
                return True
            if self._exit_state == "checking":
                return False
            self._exit_state = "checking"
        try:
            threading.Thread(target=self._confirm_close, name="moku-close-confirmation", daemon=True).start()
        except RuntimeError:
            with self._exit_lock:
                self._exit_state = "open"
            LOG.exception("Could not start desktop close confirmation")
        return False

    def _confirm_close(self):
        request_id = secrets.token_hex(16)
        confirmed = Future()
        try:
            self._window.evaluate_js(
                f"Promise.resolve(globalThis.mokuPrepareDesktopClose?.({json.dumps(request_id)}) ?? true)",
                callback=confirmed.set_result,
            )
            if confirmed.result(timeout=120) is True:
                with self._exit_lock:
                    self._exit_state = "approved"
                self._window.destroy()
                return
        except Exception:
            LOG.exception("Desktop close could not verify the page save result")
            try:
                self._window.evaluate_js(
                    f"globalThis.mokuDesktopCloseUnavailable?.({json.dumps(request_id)})"
                )
            except Exception:
                LOG.exception("Could not show desktop close confirmation error")
        with self._exit_lock:
            self._exit_state = "open"

    def _notify(self, text: str) -> None:
        if self._window is None:
            return
        script = "document.querySelector('#authStateText').textContent=" + json.dumps(text, ensure_ascii=False)
        try:
            self._window.evaluate_js(script)
        except Exception:
            pass

    def _clear_shared_cookies(self) -> bool:
        if self._window is None:
            return True
        try:
            self._window.clear_cookies()
            return True
        except Exception as error:
            LOG.warning("Desktop cookie cleanup failed (%s)", type(error).__name__)
            return False

    def _login_network_context(self) -> dict:
        context = self._auth_request("context", {})
        if (not isinstance(context, dict) or context.get("ok") is not True
                or type(context.get("authorizationGeneration")) is not int
                or context.get("proxySource") not in {"environment", "system"}
                or not isinstance(context.get("proxy"), str)):
            raise ValueError("无法读取登录网络状态，请重试")
        expected_proxy = context["proxy"] if context["proxySource"] == "environment" else ""
        if expected_proxy != self._proxy_override:
            raise ValueError("代理设置已变化，请重启 MOKU 后登录")
        return context

    def pixiv_login(self, remember: bool = False) -> dict:
        if not self._login_lock.acquire(blocking=False):
            return {"ok": False, "error": "Pixiv 登录窗口已经打开"}
        login = None
        cancel_login = None
        login_committed = False
        last_cookie_summary = None
        try:
            context = self._login_network_context()
            if not self._clear_shared_cookies():
                raise ValueError("无法清除上次的登录信息，请重启 MOKU 后再登录。")
            self._notify("正在桌面登录窗口中监控 Pixiv 授权状态…")
            login = self._window_factory(
                "MOKU — Pixiv 官方登录",
                url=LOGIN,
                width=1040,
                height=820,
                min_size=(720, 620),
                resizable=True,
                background_color="#fbf7ed",
            )
            if login is None:
                raise RuntimeError("无法创建 Pixiv 桌面登录窗口")
            request_id = secrets.token_urlsafe(24)

            def cancel_login():
                result = self._auth_request("cancel-login", {"requestId": request_id})
                if not isinstance(result, dict) or not result.get("ok"):
                    LOG.warning("Desktop login cancellation was not acknowledged")

            login.events.closing += cancel_login
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                if login.events.closed.is_set():
                    raise DesktopLoginCancelled("已取消 Pixiv 桌面登录")
                if not login.events.loaded.is_set():
                    if self.poll_interval:
                        time.sleep(self.poll_interval)
                    continue
                try:
                    rows = desktop_cookie_rows(login.get_cookies() or [])
                    summary = session_cookie_metadata(rows)
                    if summary != last_cookie_summary:
                        LOG.info(
                            "desktop auth cookie_scan total=%s php=%s eligible=%s session=%s expired=%s",
                            summary["totalRows"],
                            summary["phpRows"],
                            summary["eligibleRows"],
                            summary["sessionRows"],
                            summary["expiredRows"],
                        )
                        last_cookie_summary = summary
                    value = select_session_cookie(rows)
                except (ValueError, RuntimeError):
                    if self.poll_interval:
                        time.sleep(self.poll_interval)
                    continue
                current_url = str(login.get_current_url() or "")
                if not is_completed_pixiv_login_url(current_url):
                    self._notify("已检测到登录 Cookie，等待 Pixiv 返回首页…")
                    if self.poll_interval:
                        time.sleep(self.poll_interval)
                    continue
                self._login_network_context()
                browser_context = None
                try:
                    browser_context = login.evaluate_js("""(() => {
                        const data = document.querySelector('#__NEXT_DATA__');
                        let loggedIn = null;
                        if (data) {
                            try { loggedIn = JSON.parse(data.textContent)?.props?.pageProps?.isLoggedIn; }
                            catch { /* The backend will verify an unfamiliar page. */ }
                        }
                        return {userAgent:navigator.userAgent, languages:Array.from(navigator.languages), loggedIn};
                    })()""")
                except Exception:
                    LOG.warning("Login browser metadata unavailable")
                if isinstance(browser_context, dict) and browser_context.get("loggedIn") is False:
                    self._notify("请在登录窗口完成 Pixiv 登录。")
                    if self.poll_interval:
                        time.sleep(self.poll_interval)
                    continue
                LOG.info("desktop auth candidate host=www.pixiv.net cookie_shape=eligible")
                payload = {"session": value, "remember": bool(remember),
                           "requestId": request_id,
                           "authorizationGeneration": context["authorizationGeneration"],
                           "browserContext": browser_context}
                if login.events.closed.is_set():
                    raise DesktopLoginCancelled("已取消 Pixiv 桌面登录")
                result = self._auth_request("session", payload)
                if not isinstance(result, dict):
                    result = {"confirmationRequired": True}
                if not result.get("ok"):
                    failure = {
                        "ok": False,
                        "error": str(result.get("error") or "MOKU 未收到 Pixiv 登录信息，请重新登录。"),
                    }
                    if result.get("confirmationRequired") is True:
                        failure["confirmationRequired"] = True
                    return failure
                self._notify("Pixiv 账户已连接。")
                login_committed = True
                return {"ok": True, "remembered": bool(remember)}
            return {"ok": False, "error": "Pixiv 桌面登录等待超时，请重试"}
        except (DesktopLoginCancelled, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        except Exception:
            return {"ok": False, "error": "Pixiv 桌面登录失败，请重试"}
        finally:
            if login is not None and cancel_login is not None:
                if not login_committed and not login.events.closed.is_set():
                    cancel_login()
                login.events.closing -= cancel_login
            if login is not None and not login.events.closed.is_set():
                try:
                    login.destroy()
                except Exception:
                    pass
            self._clear_shared_cookies()
            self._login_lock.release()

    def pixiv_account_login(self) -> dict:
        result = self._auth_request("app-connect", {})
        if not isinstance(result, dict) or not result.get("ok"):
            return {"ok": False, "error": str(result.get("error") or "账号授权暂不可用") if isinstance(result, dict) else "账号授权暂不可用"}
        url = result.get("authorizeUrl", "")
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc != "app-api.pixiv.net" or parsed.path != "/web/v1/login":
            return {"ok": False, "error": "授权地址异常"}
        try:
            os.startfile(url)
            return {"ok": True}
        except OSError:
            self._auth_request("app-cancel", {"authorizeUrl": url})
            return {"ok": False, "error": "系统浏览器暂时无法打开，请重试"}

    def open_source_link(self, value: str) -> dict:
        destination=web_link(value)
        if not destination:
            return {"ok":False,"error":"来源链接无效"}
        try:
            os.startfile(destination)
            return {"ok":True}
        except OSError:
            return {"ok":False,"error":"系统浏览器暂时无法打开，可右键复制来源链接"}

    def pixiv_open_artwork(self, identifier: str) -> dict:
        if not isinstance(identifier,str) or not re.fullmatch(r"[1-9][0-9]{0,29}",identifier):
            return {"ok":False,"error":"作品 ID 无效"}
        try:
            os.startfile("https://www.pixiv.net/artworks/"+identifier)
            return {"ok":True}
        except OSError:
            return {"ok":False,"error":"系统浏览器暂时无法打开，可右键复制官网链接"}

    def pixiv_official_author(self, author: str) -> dict:
        if not isinstance(author, str) or not re.fullmatch(r"[0-9]{1,30}", author):
            return {"ok": False, "error": "作者 ID 无效"}
        if not self._login_lock.acquire(blocking=False):
            return {"ok": False, "error": "Pixiv 官方窗口已经打开"}
        official = None
        try:
            context = self._login_network_context()
            account = self._auth_request("official-context", {"author": author})
            if not account.get("ok"):
                return account
            if account["authorizationGeneration"] != context["authorizationGeneration"]:
                return {"ok": False, "error": "账号已改变，请重试"}
            official = self._window_factory("MOKU — Pixiv 官方操作", html="<html><body>正在打开 Pixiv……</body></html>",
                width=1080, height=800, min_size=(720, 600), resizable=True)
            if not official.events.loaded.wait(25):
                raise TimeoutError("official_window_timeout")
            from System import Action

            def restore():
                core = official.native.webview.CoreWebView2
                cookie = core.CookieManager.CreateCookie("PHPSESSID", account["session"], ".pixiv.net", "/")
                cookie.IsSecure = True
                cookie.IsHttpOnly = True
                core.CookieManager.AddOrUpdateCookie(cookie)
                core.Navigate("https://www.pixiv.net/users/" + author)

            official.native.Invoke(Action(restore))
            # Never expose the native bridge or credentials to the official document.
            while not official.events.closed.wait(2):
                current = self._auth_request("context", {})
                if not current.get("ok") or current.get("authorizationGeneration") != account["authorizationGeneration"]:
                    return {"ok": False, "error": "账号已改变，官网窗口已关闭"}
            return {"ok": True}
        except Exception as error:
            LOG.error("Official Pixiv window failed (%s)", type(error).__name__)
            return {"ok": False, "error": "暂时无法打开官方窗口，请重试"}
        finally:
            try:
                if official is not None and not official.events.closed.is_set():
                    official.destroy()
            finally:
                self._clear_shared_cookies()
                self._login_lock.release()

    def pixiv_logout(self, authorization_generation: int) -> dict:
        result = self._auth_request("logout", {"authorizationGeneration": authorization_generation})
        if not isinstance(result, dict):
            return {"ok": False, "error": "MOKU 本机后端响应无效"}
        return result

    def window_action(self, action: str) -> dict:
        resize_edges = {"resize-left": 1, "resize-right": 2, "resize-top": 3,
                        "resize-top-left": 4, "resize-top-right": 5, "resize-bottom": 6,
                        "resize-bottom-left": 7, "resize-bottom-right": 8}
        if not isinstance(action, str) or action not in {"state", "drag", "minimize", "toggle-maximize", "close", *resize_edges}:
            return {"ok": False, "error": "窗口操作无效"}
        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未准备好"}
        try:
            from System import Func, Object

            def dispatch():
                native = self._window.native
                frame = self._window._native_frame
                if action == "drag":
                    frame.drag()
                elif action in resize_edges:
                    frame.resize(resize_edges[action])
                elif action == "minimize":
                    frame.command(0xF020)
                elif action == "toggle-maximize":
                    frame.command(0xF120 if frame.maximized else 0xF030)
                elif action == "close":
                    native.Close()
                    return {"ok": True}
                return {"ok": True, "maximized": frame.maximized}

            return self._window.native.Invoke(Func[Object](dispatch))
        except Exception:
            if action == "close":
                with self._exit_lock:
                    self._exit_state = "open"
            LOG.exception("Desktop window action failed")
            return {"ok": False, "error": "窗口操作失败，请重试"}

    def select_folder(self) -> dict:
        if self._window is None:
            return {"selected": "", "cancelled": True, "error": "桌面窗口尚未准备好"}
        result = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        selected = str(result[0]) if result else ""
        return {"selected": selected, "cancelled": not bool(selected)}

    def _clipboard_transfer(self, text: str | None = None) -> dict:
        if self._window is None:
            return {"ok": False, "error": "桌面窗口尚未准备好"}
        try:
            current = urlsplit(self._window.get_current_url() or "")
            backend = urlsplit(self._backend_url)
            if (
                backend.scheme != "http" or backend.hostname not in {"127.0.0.1", "localhost", "::1"}
                or current.scheme != backend.scheme or current.netloc != backend.netloc
            ):
                return {"ok": False, "error": "剪贴板仅供 MOKU 页面使用"}
            return self._native_clipboard_transfer(text)
        except Exception:
            return {"ok": False, "error": "剪贴板暂时不可用，请重试"}

    def _native_clipboard_transfer(self, text: str | None) -> dict:
        from System import Func, Object
        from System.Windows.Forms import Clipboard

        def transfer():
            if text is None:
                return {"ok": True, "text": str(Clipboard.GetText())}
            Clipboard.SetText(text)
            return {"ok": True}

        # Windows clipboard access requires the native UI (STA) thread.
        return self._window.native.Invoke(Func[Object](transfer))

    def read_clipboard(self) -> dict:
        return self._clipboard_transfer()

    def write_clipboard(self, text: str) -> dict:
        if not isinstance(text, str) or not text or len(text) > 2 * 1024 * 1024:
            return {"ok": False, "error": "没有可复制的文字或文字过长"}
        return self._clipboard_transfer(text)


@contextmanager
def selected_webview_proxy(proxy: str, *, background_timers: bool = False):
    """Use the backend's selected local proxy for every window in this host."""
    if not proxy and not background_timers:
        yield
        return
    clean = normalize_loopback_proxy(proxy) if proxy else ""
    if proxy and not clean:
        raise ValueError("桌面代理地址无效")
    name = "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"
    inherited = os.environ.get(name)
    arguments = [inherited or ""]
    if clean:
        arguments.extend([f"--proxy-server={clean}", "--proxy-bypass-list=127.0.0.1;localhost;[::1]"])
    if background_timers:
        arguments.extend(["--disable-background-timer-throttling", "--disable-renderer-backgrounding"])
    os.environ[name] = " ".join(arguments).strip()
    try:
        yield
    finally:
        if inherited is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = inherited


def _fit_main_window(window) -> None:
    """Set a centred restore size, then fill the monitor work area before first show."""
    from System.Drawing import Size
    from System.Windows.Forms import FormStartPosition, FormWindowState, Screen
    from moku.desktop.frame import NativeWindowFrame

    native = window.native
    native.WindowState = FormWindowState.Normal
    def browser_navigation(direction):
        core = native.webview.CoreWebView2
        if core is None:
            return False
        core.PostWebMessageAsJson(json.dumps({"type":"moku-history","direction":direction}))
        return True

    window._native_frame = NativeWindowFrame(native, browser_navigation=browser_navigation)
    area = Screen.FromHandle(native.Handle).WorkingArea
    scale = window._native_frame.dpi / 96.0
    width = int(min(1180 * scale, area.Width * .88))
    height = int(min(760 * scale, area.Height * .88))
    native.StartPosition = FormStartPosition.Manual
    native.MinimumSize = Size(min(int(480 * scale), width), min(int(360 * scale), height))
    native.SetBounds(area.X + (area.Width - width) // 2,
                     area.Y + (area.Height - height) // 2, width, height)
    native.WindowState = FormWindowState.Maximized


def start_desktop(
    url: str,
    storage_path: Path,
    proxy: str = "",
    *,
    desktop_auth_token: str = "",
    on_ready: Callable[[], None] | None = None,
) -> None:
    environment_proxy = normalize_loopback_proxy(os.getenv("HTTPS_PROXY") or os.getenv("https_proxy") or "")
    native_override = environment_proxy if environment_proxy == normalize_loopback_proxy(proxy) else ""
    api = DesktopApi(
        proxy_override=native_override,
        backend_url=url,
        desktop_auth_token=desktop_auth_token,
    )
    webview.settings["DRAG_REGION_DIRECT_TARGET_ONLY"] = True
    window = webview.create_window(
        f"MOKU v{__version__} — Pixiv 搜图与采集",
        url,
        js_api=api,
        width=1180,
        height=760,
        min_size=(480, 360),
        resizable=True,
        background_color="#fbf7ed",
        text_select=True,
        frameless=True,
        easy_drag=False,
        maximized=True,
    )
    window.events.before_show += _fit_main_window
    api._window = window
    window.events.closing += api._on_closing
    storage_path.mkdir(parents=True, exist_ok=True)
    start_options = dict(gui="edgechromium", private_mode=False, storage_path=str(storage_path), debug=False)
    # Windows proxy selection remains dynamic in the native browser. Only an
    # explicit environment proxy needs bridging: WebView2 ignores HTTPS_PROXY.
    with selected_webview_proxy(native_override, background_timers=True):
        if on_ready is None:
            webview.start(**start_options)
            return
        confirmation = Future()

        def confirm_when_ready():
            try:
                deadline = time.monotonic() + 25
                while not window.events.loaded.wait(.1):
                    if window.events.closed.is_set() or time.monotonic() >= deadline:
                        raise RuntimeError("新版桌面页面未能完成加载")
                if window.events.closed.is_set() or not window.evaluate_js(
                    "document.documentElement.dataset.mokuReady === '1' && "
                    "typeof window.pywebview?.api?.window_action === 'function'"
                ):
                    raise RuntimeError("新版桌面页面未能初始化")
                on_ready()
            except Exception as error:
                confirmation.set_exception(error)
                if not window.events.closed.is_set():
                    with api._exit_lock:
                        api._exit_state = "approved"
                    window.destroy()
            else:
                confirmation.set_result(None)

        webview.start(confirm_when_ready, **start_options)
        try:
            confirmation.result(timeout=2)
        except TimeoutError as error:
            if confirmation.done():
                raise
            raise RuntimeError("新版桌面窗口在确认前关闭") from error
