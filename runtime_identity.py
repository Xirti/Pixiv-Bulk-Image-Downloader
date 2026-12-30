"""Process coordination and code identity, independent of server startup."""
from __future__ import annotations

import ctypes
from contextlib import contextmanager
from ctypes import wintypes
from functools import cache
import hashlib
import sys
import time
from pathlib import Path


@cache
def _process_kernel():
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.GetProcessTimes.restype = wintypes.BOOL
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    kernel.ReleaseMutex.argtypes = [wintypes.HANDLE]
    kernel.ReleaseMutex.restype = wintypes.BOOL
    return kernel


def process_handle_identity(handle) -> int:
    api = _process_kernel()
    created, exited, kernel, user = (wintypes.FILETIME() for _ in range(4))
    if not api.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited), ctypes.byref(kernel), ctypes.byref(user)):
        raise ctypes.WinError(ctypes.get_last_error())
    return (created.dwHighDateTime << 32) | created.dwLowDateTime


def process_identity(pid: int) -> int | None:
    """Creation time identifies PID reuse. Access denial retains the lease."""
    api = _process_kernel()
    handle = api.OpenProcess(0x1000 | 0x100000, False, pid)
    if not handle:
        error = ctypes.get_last_error()
        if error == 87:
            return None
        if error == 5:
            return -1
        raise ctypes.WinError(error)
    try:
        if api.WaitForSingleObject(handle, 0) == 0:
            return None
        return process_handle_identity(handle)
    finally:
        api.CloseHandle(handle)


@cache
def current_user_sid() -> str:
    """Identify the process user independently of profile paths and logon sessions."""
    kernel = _process_kernel()
    kernel.GetCurrentProcess.argtypes = []
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel.LocalFree.restype = wintypes.HLOCAL
    security = ctypes.WinDLL("advapi32", use_last_error=True)
    security.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    security.OpenProcessToken.restype = wintypes.BOOL
    security.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                             wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    security.GetTokenInformation.restype = wintypes.BOOL
    security.ConvertSidToStringSidW.argtypes = [wintypes.LPVOID, ctypes.POINTER(wintypes.LPWSTR)]
    security.ConvertSidToStringSidW.restype = wintypes.BOOL
    token = wintypes.HANDLE()
    if not security.OpenProcessToken(kernel.GetCurrentProcess(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        required = wintypes.DWORD()
        if not security.GetTokenInformation(token, 1, None, 0, ctypes.byref(required)):  # TokenUser
            if ctypes.get_last_error() != 122:  # ERROR_INSUFFICIENT_BUFFER
                raise ctypes.WinError(ctypes.get_last_error())
        buffer = ctypes.create_string_buffer(required.value)
        if not security.GetTokenInformation(token, 1, buffer, len(buffer), ctypes.byref(required)):
            raise ctypes.WinError(ctypes.get_last_error())
        class TokenUser(ctypes.Structure):
            _fields_ = [("sid", wintypes.LPVOID), ("attributes", wintypes.DWORD)]
        user = ctypes.cast(buffer, ctypes.POINTER(TokenUser)).contents
        sid = wintypes.LPWSTR()
        if not security.ConvertSidToStringSidW(user.sid, ctypes.byref(sid)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            return sid.value
        finally:
            kernel.LocalFree(ctypes.cast(sid, wintypes.HLOCAL))
    finally:
        kernel.CloseHandle(token)


@cache
def windows_boot() -> tuple[str | None, int]:
    """Return Windows' boot counter, when available, and a FILETIME bound."""
    import winreg

    uptime = _process_kernel().GetTickCount64
    uptime.argtypes = []
    uptime.restype = ctypes.c_ulonglong
    # Sample wall time first, so a scheduling delay makes this bound earlier.
    now = time.time_ns()
    ticks = uptime()
    before_boot = now // 100 + 116_444_736_000_000_000 - ticks * 10_000 - 10_000_000
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Control\Session Manager\Memory Management\PrefetchParameters") as key:
            boot, kind = winreg.QueryValueEx(key, "BootId")
    except OSError:
        return None, before_boot
    return (str(boot) if kind == winreg.REG_DWORD else None), before_boot


@contextmanager
def named_mutex(name: str, timeout_seconds: float = 30.0, *, check=None):
    """Acquire a Windows mutex, including one abandoned by a terminated process."""
    api = _process_kernel()
    handle = api.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        deadline = time.monotonic() + timeout_seconds
        while True:
            if check is not None:
                check()
            remaining = max(0, int((deadline - time.monotonic()) * 1000))
            result = api.WaitForSingleObject(handle, min(50, remaining) if check is not None else remaining)
            if result != 0x102:  # WAIT_TIMEOUT
                break
            if check is None or time.monotonic() >= deadline:
                raise TimeoutError("MOKU process lock timeout")
        if result not in {0, 0x80}:  # WAIT_OBJECT_0, WAIT_ABANDONED
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            if check is not None:
                check()
            yield
        finally:
            api.ReleaseMutex(handle)
    finally:
        api.CloseHandle(handle)


@contextmanager
def presence_handle(name: str):
    """Open a shared process marker and expose its handle for child inheritance."""
    api = _process_kernel()
    ctypes.set_last_error(0)
    handle = api.CreateMutexW(None, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    existed = ctypes.get_last_error() == 183  # ERROR_ALREADY_EXISTS
    try:
        yield handle, existed
    finally:
        api.CloseHandle(handle)


@contextmanager
def process_presence(name: str):
    """Hold a shared presence marker, released automatically on process exit."""
    with presence_handle(name) as (_, existed):
        yield existed


CODE_GENERATION_FILES = (
    'moku/__init__.py',
    'moku/accounts/__init__.py',
    'moku/accounts/app_config.py',
    'moku/accounts/auth_method.py',
    'moku/accounts/auth_store.py',
    'moku/accounts/authorization.py',
    'moku/accounts/client.py',
    'moku/accounts/cloud_actions.py',
    'moku/accounts/cloud_state.py',
    'moku/accounts/pages.py',
    'moku/accounts/web_cloud.py',
    'moku/desktop/__init__.py',
    'moku/desktop/client.py',
    'moku/desktop/folder_picker.py',
    'moku/desktop/frame.py',
    'moku/desktop/installation.py',
    'moku/desktop/login_context.py',
    'moku/desktop/pixiv_login.py',
    'moku/downloads/__init__.py',
    'moku/downloads/admission.py',
    'moku/downloads/batch.py',
    'moku/downloads/catalog.py',
    'moku/downloads/execution.py',
    'moku/downloads/history.py',
    'moku/downloads/media.py',
    'moku/downloads/naming.py',
    'moku/downloads/pipeline.py',
    'moku/downloads/plan.py',
    'moku/downloads/publish.py',
    'moku/downloads/requests.py',
    'moku/downloads/session.py',
    'moku/downloads/ugoira.py',
    'moku/downloads/workspace.py',
    'moku/gallery/__init__.py',
    'moku/gallery/aliases.py',
    'moku/gallery/app.py',
    'moku/gallery/artists.py',
    'moku/gallery/artwork.py',
    'moku/gallery/discovery.py',
    'moku/gallery/popularity.py',
    'moku/gallery/previews.py',
    'moku/gallery/requests.py',
    'moku/gallery/search.py',
    'moku/gallery/sessions.py',
    'moku/gallery/web.py',
    'moku/http_routes.py',
    'moku/lookup/__init__.py',
    'moku/lookup/browser.py',
    'moku/lookup/results.py',
    'moku/lookup/search.py',
    'moku/network/__init__.py',
    'moku/network/browser_profile.py',
    'moku/network/browser_transport.py',
    'moku/network/budget.py',
    'moku/network/config.py',
    'moku/network/coordinator.py',
    'moku/network/download_feedback.py',
    'moku/network/rhythm.py',
    'moku/network/transport.py',
    'moku/pixiv_adapter.py',
    'moku/pixiv_read_trace.py',
    'moku/read_scope.py',
    'moku/updates/__init__.py',
    'moku/updates/install.py',
    'moku/updates/manager.py',
    'moku/updates/package.py',
    'moku/updates/policy.py',
    'moku/updates/security.py',
    'moku_app.py',
    'release_trust.py',
    'runtime_identity.py',
    'server.py',
    'version.py',
    'web/account-page.css',
    'web/account-page.js',
    'web/account-session.js',
    'web/account-settings.js',
    'web/adaptive-layout.js',
    'web/app-updates.js',
    'web/app.js',
    'web/artist-page.css',
    'web/artist-page.js',
    'web/artwork-cards.js',
    'web/artwork-detail-view.js',
    'web/browse-options.js',
    'web/card-interaction.js',
    'web/cloud-controls.css',
    'web/cloud-controls.js',
    'web/desktop-exit.js',
    'web/desktop-style.css',
    'web/detail-image-cache.js',
    'web/discovery-page.css',
    'web/discovery-page.js',
    'web/download-form.js',
    'web/download-history.js',
    'web/download-naming.js',
    'web/download-progress.js',
    'web/download-statistics.css',
    'web/download-statistics.js',
    'web/download-tasks.js',
    'web/gallery-interaction.js',
    'web/gallery-layout.js',
    'web/gallery-views.js',
    'web/history-input.js',
    'web/image-source.js',
    'web/image-stage.js',
    'web/image-viewer.js',
    'web/index.html',
    'web/interaction.css',
    'web/media-budget.js',
    'web/media-decode.js',
    'web/navigation-history.js',
    'web/navigation.css',
    'web/page-context-menu.js',
    'web/page-reads.js',
    'web/popularity.js',
    'web/preview-image-cache.js',
    'web/preview-image-retry.js',
    'web/preview-layout.js',
    'web/request-client.js',
    'web/request-policy.js',
    'web/search-lifecycle.js',
    'web/search-page-cache.js',
    'web/selection-store.js',
    'web/sensitive-image-reveals.js',
    'web/source-search.css',
    'web/source-search.js',
    'web/style.css',
    'web/text-context-menu.js',
    'web/theme.js',
    'web/ugoira-preview.js',
    'web/update-notice.js',
    'web/viewport.js',
    'web/workspace-sync.js',
)


def compute_code_generation(
    *, root: Path | None = None, files: tuple[str, ...] = CODE_GENERATION_FILES,
    executable: Path | None = None, frozen: bool | None = None,
) -> str:
    """Include loose web resources when deciding whether a backend is reusable."""
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    resource_root = Path(root or getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    inputs = [(name, resource_root / name) for name in files
              if not is_frozen or name.startswith("web/")]
    if is_frozen:
        inputs.insert(0, ("executable", Path(executable or sys.executable).resolve()))
    digest = hashlib.sha256()
    for name, path in inputs:
        digest.update(name.replace("\\", "/").encode("utf-8"))
        digest.update(b"\0")
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
        digest.update(b"\0")
    prefix = "bundle" if is_frozen else "source"
    return f"{prefix}-sha256:{digest.hexdigest()}"
