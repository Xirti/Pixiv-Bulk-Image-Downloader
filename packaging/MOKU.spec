# -*- mode: python ; coding: utf-8 -*-

from PyInstaller.utils.hooks import collect_all
import hashlib
import os
from pathlib import Path

# This policy is embedded in the EXE, not read from a replaceable resource.
root = Path(SPECPATH).parent
policy = root / 'build' / 'release-policy.py'
policy.parent.mkdir(parents=True, exist_ok=True)
policy_source = 'import sys\nsys._moku_signed_build = ' + repr(os.environ.get('MOKU_SIGNED_BUILD') == '1') + '\n'
if not policy.exists() or policy.read_text(encoding='utf-8') != policy_source:
    policy.write_text(policy_source, encoding='utf-8')

# PyInstaller caches the icon path. A content-derived path refreshes resources
# when the artwork is replaced at the same source filename.
icon_bytes = (root / 'assets' / 'moku-icon.ico').read_bytes()
icon_file = policy.parent / ('moku-icon-' + hashlib.sha256(icon_bytes).hexdigest() + '.ico')
if not icon_file.exists() or icon_file.read_bytes() != icon_bytes:
    icon_file.write_bytes(icon_bytes)


WINDOWS_X64_EXCLUDED_PATHS = (
    "pywebview-android.jar",
    "platforms/android/",
    "platforms/cef.py",
    "platforms/cocoa.py",
    "platforms/gtk.py",
    "platforms/mshtml.py",
    "platforms/qt.py",
    "webbrowserinterop.x86.dll",
    "ffi/dlls/x86/",
    ".pdb",
)
WINDOWS_X64_EXCLUDED_MODULES = (
    "webview.platforms.android",
    "webview.platforms.cef",
    "webview.platforms.cocoa",
    "webview.platforms.gtk",
    "webview.platforms.mshtml",
    "webview.platforms.qt",
)
WINDOWS_X64_WEBVIEW_BACKENDS = (
    "webview.platforms.edgechromium",
    "webview.platforms.winforms",
    "webview.platforms.win32",
)
# pywebview 6.2.1 resolves every WebView2Loader runtime directory while
# importing edgechromium, even on x64. Keep these small loader directories;
# the x64 process only loads the matching win-x64 binary.
PYWEBVIEW_REQUIRED_LOADER_RUNTIMES = (
    "runtimes/win-arm64/",
    "runtimes/win-x64/",
    "runtimes/win-x86/",
)
ALLOWED_TOP_LEVEL_METADATA = (
    "clr_loader-0.3.1.dist-info",
    "curl_cffi-0.17.0.dist-info",
    "certifi-2026.10.23.dist-info",
    "pillow-12.3.0.dist-info",
    "pythonnet-3.1.0.dist-info",
    "pywebview-6.2.1.dist-info",
)


def filter_windows_x64(rows):
    filtered = []
    for row in rows:
        values = row if isinstance(row, (tuple, list)) else (row,)
        normalized = " ".join(str(value) for value in values).replace("\\", "/").lower()
        module_name = str(row).lower() if isinstance(row, str) else ""
        if any(marker in normalized for marker in WINDOWS_X64_EXCLUDED_PATHS):
            continue
        if any(
            module_name == prefix or module_name.startswith(prefix + ".")
            for prefix in WINDOWS_X64_EXCLUDED_MODULES
        ):
            continue
        if ".dist-info/" in normalized:
            metadata_name = normalized.split(".dist-info/", 1)[0].split("/")[-1] + ".dist-info"
            if metadata_name not in ALLOWED_TOP_LEVEL_METADATA:
                continue
        filtered.append(row)
    return filtered


pythonnet_datas, pythonnet_binaries, pythonnet_hiddenimports = collect_all('pythonnet')
clr_datas, clr_binaries, clr_hiddenimports = collect_all('clr_loader')
webview_datas, webview_binaries, webview_hiddenimports = collect_all('webview')
curl_datas, curl_binaries, curl_hiddenimports = collect_all('curl_cffi')

pythonnet_datas = filter_windows_x64(pythonnet_datas)
pythonnet_binaries = filter_windows_x64(pythonnet_binaries)
clr_datas = filter_windows_x64(clr_datas)
clr_binaries = filter_windows_x64(clr_binaries)
webview_datas = filter_windows_x64(webview_datas)
webview_binaries = filter_windows_x64(webview_binaries)
webview_hiddenimports = filter_windows_x64(webview_hiddenimports)
webview_hiddenimports = sorted(set(webview_hiddenimports + list(WINDOWS_X64_WEBVIEW_BACKENDS)))

a = Analysis(
    [str(root / 'moku_app.py')],
    pathex=[],
    binaries=pythonnet_binaries + clr_binaries + webview_binaries + curl_binaries,
    datas=[(str(root / 'web'), 'web')] + pythonnet_datas + clr_datas + webview_datas + curl_datas,
    hiddenimports=pythonnet_hiddenimports + clr_hiddenimports + webview_hiddenimports + curl_hiddenimports + ['clr'],
    hookspath=[str(Path(SPECPATH) / 'hooks')],
    hooksconfig={},
    runtime_hooks=[str(policy)],
    # Pillow helpers also reference NumPy for optional typing/array support.
    # No MOKU conversion path uses arrays; exclude the entire unused closure.
    excludes=['numpy'],
    noarchive=False,
    optimize=0,
)
# PyInstaller hooks may append platform assets after the explicit inputs above.
# Filter the completed Analysis tables as a second layer before PYZ/COLLECT.
a.binaries = filter_windows_x64(a.binaries)
a.datas = filter_windows_x64(a.datas)
a.pure = filter_windows_x64(a.pure)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='MOKU',
    icon=str(icon_file),
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='MOKU',
)
