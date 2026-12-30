"""HTTP parameter formats and POST limits. Authorization remains with the local server."""
import sqlite3
from types import MappingProxyType
from urllib.parse import parse_qs


DESKTOP_AUTH_PATHS = frozenset({
    '/api/desktop/auth/cancel',
    '/api/desktop/auth/app-cancel',
    '/api/desktop/auth/app-connect',
    '/api/desktop/auth/context',
    '/api/desktop/auth/logout',
    '/api/desktop/auth/official-context',
    '/api/desktop/auth/session',
    '/api/desktop/update-restart',
})

POST_ROUTES = MappingProxyType({
    '/api/updates': (2048, '_post_updates'),
    '/api/desktop/update-restart': (1024, '_post_update_restart'),
    '/api/ui/guide': (1024, '_post_guide_seen'),
    '/api/network/policy': (1024, '_post_request_policy'),
    '/api/settings': (16384, '_post_cloud'),
    '/api/settings/pixiv': (2048, '_post_display_settings'),
    '/api/cloud/read': (2048, '_post_cloud'),
    '/api/cloud/write': (16384, '_post_cloud'),
    '/api/cloud/sync': (2048, '_post_cloud'),
    '/api/cloud/clear-cache': (2048, '_post_cloud'),
    '/api/auth/logout': (4096, '_post_logout'),
    '/api/auth/method': (1024, '_post_auth_method'),
    '/api/auth/web-search': (1024, '_post_web_search'),
    '/api/desktop/auth/session': (4096, '_post_desktop_session'),
    '/api/desktop/auth/cancel': (1024, '_post_cancel_search'),
    '/api/desktop/auth/logout': (4096, '_post_desktop_logout'),
    '/api/desktop/auth/context': (1024, '_post_desktop_context'),
    '/api/desktop/auth/app-connect': (1024, '_post_desktop_app_connect'),
    '/api/desktop/auth/app-cancel': (8192, '_post_desktop_app_cancel'),
    '/api/desktop/auth/official-context': (1024, '_post_official_context'),
    '/api/account/seen': (65536, '_post_account_seen'),
    '/api/account/callback': (16384, '_post_account_callback'),
    '/api/system/select-folder': (4096, '_post_select_folder'),
    '/api/library/history/clear': (4096, '_post_clear_history'),
    '/api/library/history/delete': (65536, '_post_delete_history'),
    '/api/library/history/open': (4096, '_post_open_history'),
    '/api/workspace/basket/confirm-pages': (4096, '_post_confirm_basket_pages'),
    '/api/workspace/basket': (8388608, '_post_save_basket'),
    '/api/workspace/task': (4194304, '_post_save_task'),
    '/api/workspace/task/delete': (4096, '_post_delete_task'),
    '/api/workspace/task/migrate': (4096, '_post_migrate_task'),
    '/api/workspace/recent': (8192, '_post_recent_search'),
    '/api/pixiv/search/cancel': (4096, '_post_cancel_search'),
    '/api/pixiv/read/promote': (4096, '_post_promote_read'),
    '/api/pixiv/ugoira/cancel': (4096, '_post_cancel_search'),
    '/api/pixiv/download/cancel': (4096, '_post_cancel_download'),
    '/api/pixiv/batch-download': (65536, '_post_pixiv_batch_download'),
    '/api/pixiv/download': (16384, '_post_pixiv_download'),
})

def query_values(raw: str, *, keep_blank_values: bool = False) -> dict[str, str]:
    """Repeated keys take their first value, as in every MOKU endpoint."""
    return {key: values[0] for key, values in parse_qs(raw, keep_blank_values=keep_blank_values).items()}


def history_response(history, raw: str) -> tuple[dict, int]:
    query = query_values(raw)
    try:
        page = int(query.get("page", "1"))
        text = query.get("query", "")
        if not 1 <= page <= 100000 or len(text) > 120:
            raise ValueError("invalid pagination")
    except ValueError:
        return {"error": "历史页码或搜索内容无效"}, 400
    try:
        return history.list(page=page, query=text, include_ids=query.get("includeIds") == "1"), 200
    except (OSError, ValueError, sqlite3.Error):
        return {"error": "无法读取本机下载历史，请检查资料目录"}, 500


def statistics_response(history, raw: str) -> tuple[dict, int]:
    raw_year = query_values(raw).get("year")
    try:
        year = int(raw_year) if raw_year is not None else None
        return history.statistics(year=year), 200
    except ValueError:
        return {"error": "统计年份或记录日期无效"}, 400
    except (OSError, sqlite3.Error):
        return {"error": "无法读取本机下载统计，请检查资料目录"}, 500


def catalog_response(catalog, raw: str) -> tuple[dict, int]:
    ids = query_values(raw).get("ids", "").split(",")
    if len(ids) > 100 or any(not pid.isdigit() or len(pid) > 30 for pid in ids):
        return {"error": "作品 ID 无效"}, 400
    try:
        pages = catalog.downloaded_pages_many(ids)
        return {"pages": {pid: sorted(found) for pid, found in pages.items()}}, 200
    except (OSError, ValueError, sqlite3.Error):
        return {"error": "无法检查已下载的文件"}, 500
