from __future__ import annotations

import html
import re
import urllib.parse
import unicodedata
from collections.abc import Callable
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from typing import Any


class PixivPolicyError(ValueError):
    pass


class ArtworkVisibilityError(PixivPolicyError):
    """The source explicitly marks this artwork unavailable to this view."""


class ArtworkRatingError(PixivPolicyError):
    """The artwork's rating is outside the current content filter."""


# The legacy allow_r18 argument authorizes adult ratings. Exact R-18 / R-18G
# filtering belongs to the requested content mode, after normalization.
CONTENT_RESTRICTIONS = {0: "safe", 1: "r18", 2: "r18g"}
RESTRICTED_CONTENT = frozenset({"r18", "r18g"})
CONTENT_MODES = frozenset({"safe", "all"}) | RESTRICTED_CONTENT


def matches_content_mode(restriction: str, mode: str) -> bool:
    return mode == "all" or restriction == mode


def _integer_field(raw: dict[str, Any], field: str, default: int = 0, *, nullable: bool = False) -> int:
    value = raw.get(field, default)
    if nullable and (value is None or value == ""):
        value = default
    if type(value) is int:
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?[0-9]+", value):
        try:
            return int(value)
        except ValueError:
            pass
    raise PixivPolicyError(f"invalid {field}")


JST = timezone(timedelta(hours=9))


def publication_keys(value: Any) -> tuple[str, str]:
    """Derive the filter date and precise sort key from a single JST conversion."""
    text = str(value or "")
    if not text:
        return "", ""
    try:
        if len(text) == 10:
            # A calendar day alone provides no ordering within that day.
            return date.fromisoformat(text).isoformat(), ""
        timestamp = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if timestamp.tzinfo is None:
            timestamp = timestamp.replace(tzinfo=JST)
        stamp = timestamp.astimezone(JST).isoformat(timespec="microseconds")
        return stamp[:10], stamp
    except (ValueError, OverflowError):
        return "", ""


def publication_date(value: Any) -> str:
    return publication_keys(value)[0]


def publication_timestamp(value: Any) -> str:
    return publication_keys(value)[1]


def publication_day_upper_bound(day: date | str) -> str:
    """An unknown time may be anywhere in this JST day, including its last instant."""
    calendar_day = day.isoformat() if isinstance(day, date) else str(day)
    return calendar_day + "T23:59:59.999999+09:00"


def resolve_web_path(root: Path, request_path: str) -> Path:
    decoded = urllib.parse.unquote(urllib.parse.urlsplit(request_path).path)
    relative = decoded.lstrip("/") or "index.html"
    if any(part in {"..", "."} for part in Path(relative).parts) or Path(relative).is_absolute():
        raise PixivPolicyError("invalid static path")
    root_resolved = root.resolve(); candidate = (root_resolved / relative).resolve()
    if not candidate.is_relative_to(root_resolved):
        raise PixivPolicyError("static path escapes web root")
    return candidate


def validate_web_artwork(
    raw: dict[str, Any], allow_r18: bool = False, *, detail: bool = False, logged_in: bool = False,
    observe_audience: Callable[[str, bool], None] | None = None,
) -> str:
    if not isinstance(raw, dict):
        raise PixivPolicyError("invalid artwork data")
    required = ("xRestrict", "isUnlisted", "isLoginOnly") if detail else ("xRestrict", "isUnlisted")
    if any(field not in raw for field in required):
        raise PixivPolicyError("missing public policy field")
    restriction = _integer_field(raw, "xRestrict")
    if restriction not in CONTENT_RESTRICTIONS:
        raise PixivPolicyError("invalid xRestrict")
    rating = CONTENT_RESTRICTIONS[restriction]
    login_only = bool(raw.get("isLoginOnly"))
    if observe_audience is not None:
        observe_audience(rating, login_only)
    if restriction != 0 and not allow_r18:
        raise ArtworkRatingError("restricted artwork")
    if raw["isUnlisted"]:
        raise ArtworkVisibilityError("该作品未公开列出，请使用原链接在 Pixiv 官网查看")
    if raw.get("isMasked"):
        raise ArtworkVisibilityError("Pixiv 只返回了作品的遮罩内容，请在官网确认当前账号能否查看")
    if _integer_field(raw, "visibilityScope") != 0:
        raise ArtworkVisibilityError("该作品的公开范围受限，请在 Pixiv 官网确认当前账号能否查看")
    if login_only and not logged_in:
        raise ArtworkVisibilityError("该作品仅对登录用户开放，请在 Pixiv 官网登录后查看")
    return rating


def is_allowed_pixiv_url(url: str, image_only: bool = False) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.username or parsed.password or parsed.port not in (None, 443):
            return False
        host = (parsed.hostname or "").lower()
    except ValueError:
        return False
    if host == "i.pximg.net":
        return bool(image_only)
    return host == "www.pixiv.net"


def _plain_text(value: Any) -> str:
    if not value:
        return ""
    text = re.sub(r"<br\s*/?>", " ", str(value), flags=re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def bookmark_count(raw: dict[str, Any]) -> int | None:
    value = raw.get("bookmarkCount")
    if isinstance(value, bool) or value is None:
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return None


def small_full_preview_url(url: str, *, optional: bool = False) -> str:
    """Use a bounded, uncropped CDN derivative, never an original or square crop."""
    parsed = urllib.parse.urlsplit(url)
    image = re.fullmatch(
        r"(?:/c/[^/]+)?/(?:img-master|custom-thumb)/"
        r"(img/\d{4}(?:/\d{2}){5}/\d+(?:-[0-9a-f]{32})?(?:_(?:p\d+|ugoira\d+))?)_"
        r"(?:square|custom|master)1200\.jpg",
        parsed.path,
    )
    if image is None:
        if optional:
            return ""
        raise PixivPolicyError("Pixiv 完整预览地址格式异常")
    return parsed._replace(
        path=f"/c/540x540_70/img-master/{image.group(1)}_master1200.jpg",
        fragment="",
    ).geturl()


def image_proxy_url(url: str) -> str:
    """Keep path separators literal, escaping nested query data as one value."""
    return "/api/pixiv/image?url=" + urllib.parse.quote(url, safe=":/")


def artwork_thumbnail(value: Any) -> str:
    """An approved artwork summary may have no usable thumbnail."""
    if not is_allowed_pixiv_url(value, image_only=True):
        return ""
    preview = small_full_preview_url(value, optional=True)
    return image_proxy_url(preview) if preview else ""


def artwork_classification(raw: dict[str, Any]) -> tuple[str, bool]:
    kinds = {0: "illustration", 1: "manga", 2: "ugoira"}
    kind = _integer_field(raw, "illustType", nullable=True)
    ai = _integer_field(raw, "aiType", 1, nullable=True)
    if kind not in kinds or ai not in {0, 1, 2}:
        raise PixivPolicyError("Pixiv 作品类型或 AI 标记无效")
    return kinds[kind], ai == 2


def normalize_search_item(
    raw: dict[str, Any], allow_r18: bool = False, *, logged_in: bool = False,
) -> dict[str, Any]:
    restriction = validate_web_artwork(raw, allow_r18, logged_in=logged_in)
    artwork_id = str(raw.get("id") or "")
    if not valid_pixiv_id(artwork_id):
        raise PixivPolicyError("invalid artwork id")
    proxy = artwork_thumbnail(raw.get("url"))
    raw_tags = raw.get("tags")
    if isinstance(raw_tags, dict):
        raw_tags = raw_tags.get("tags") or raw_tags.get("data") or []
    tags = raw_tags if isinstance(raw_tags, list) else []
    normalized_tags = []
    for tag in tags[:30]:
        if isinstance(tag, dict):
            tag = tag.get("tag") or tag.get("name") or ""
        clean_tag = str(tag).strip()
        if clean_tag:
            normalized_tags.append(clean_tag)
    width = max(0, _integer_field(raw, "width", nullable=True))
    height = max(0, _integer_field(raw, "height", nullable=True))
    work_type, ai_generated = artwork_classification(raw)
    day, stamp = publication_keys(raw.get("createDate"))
    return {
        "id": artwork_id,
        "restriction": restriction,
        "loginOnly": bool(raw.get("isLoginOnly")),
        "source": "pixiv",
        "title": str(raw.get("title") or "未命名作品"),
        "artist": str(raw.get("userName") or "未知画师"),
        "userId": str(raw.get("userId") or ""),
        "tags": normalized_tags,
        "pages": max(1, _integer_field(raw, "pageCount", 1, nullable=True)),
        "width": width,
        "height": height,
        "bookmarks": bookmark_count(raw),
        "date": day,
        "sortDate": stamp,
        "description": _plain_text(raw.get("description")),
        "workType": work_type,
        "aiGenerated": ai_generated,
        "thumb": proxy,
        "qualities": [
            {"id": "original", "label": "Pixiv 原图", "width": width, "height": height},
            {"id": "regular", "label": "Pixiv 常规预览", "width": 0, "height": 0},
        ],
        "formats": [{"id": "source", "label": "保留源格式（推荐）"}],
    }


def copy_search_item(item: dict) -> dict:
    """Detach the mutable fields of a normalized list row before issuing URLs."""
    result = item.copy()
    if "tags" in item:
        result["tags"] = item["tags"].copy()
    for field in ("qualities", "formats", "pageImages"):
        if field in item:
            result[field] = [entry.copy() for entry in item[field]]
    return result


SEARCH_TYPES = {
    "all": ("artworks", "all", "illustManga"),
    "illustration": ("illustrations", "illust", "illust"),
    "manga": ("manga", "manga", "manga"),
    "ugoira": ("illustrations", "ugoira", "illust"),
}


def build_search_url(tag: str, page: int, mode: str = "safe", start_date=None, end_date=None, *, work_type: str = "all") -> str:
    if mode not in {"safe", "r18"}:
        raise PixivPolicyError("unsupported search mode")
    if work_type not in SEARCH_TYPES:
        raise PixivPolicyError("unsupported search type")
    route, remote_type, _block_key = SEARCH_TYPES[work_type]
    clean_tag = str(tag).strip()[:60] or "原创"
    encoded = urllib.parse.quote(clean_tag, safe="")
    params = {"word": clean_tag, "order": "date_d", "mode": mode, "p": max(1, int(page)), "s_mode": "s_tag_full", "type": remote_type, "lang": "zh"}
    if start_date and end_date:
        params["scd"] = start_date.isoformat(); params["ecd"] = end_date.isoformat()
    query = urllib.parse.urlencode(params)
    return f"https://www.pixiv.net/ajax/search/{route}/{encoded}?{query}"


def search_response_block(data: dict, work_type: str = "all") -> dict:
    if work_type not in SEARCH_TYPES:
        raise PixivPolicyError("unsupported search type")
    body = data.get("body")
    if not isinstance(body, dict):
        raise PixivPolicyError("Pixiv 搜索数据格式异常")
    block = body.get(SEARCH_TYPES[work_type][2])
    if not isinstance(block, dict) or not isinstance(block.get("data"), list):
        raise PixivPolicyError("Pixiv 搜索数据格式异常")
    return block


def _validated_user_id(user_id: str) -> str:
    clean = str(user_id or "").strip()
    if not valid_pixiv_id(clean):
        raise PixivPolicyError("invalid Pixiv user id")
    return clean


def build_user_search_url(author: str, *, page: int = 1) -> str:
    clean = str(author or "").strip()[:60]
    if not clean:
        raise PixivPolicyError("empty Pixiv author name")
    query = urllib.parse.urlencode({"nick": clean, "s_mode": "s_usr_full", "i": 1, "p": page, "lang": "zh"})
    return f"https://www.pixiv.net/ajax/search/users?{query}"


def build_user_profile_all_url(user_id: str) -> str:
    return f"https://www.pixiv.net/ajax/user/{_validated_user_id(user_id)}/profile/all?lang=zh"


def build_user_profile_works_url(user_id: str, artwork_ids) -> str:
    clean_user_id = _validated_user_id(user_id)
    ids: list[str] = []
    seen: set[str] = set()
    for artwork_id in artwork_ids:
        clean = str(artwork_id or "").strip()
        if not valid_pixiv_id(clean) or clean in seen:
            continue
        seen.add(clean)
        ids.append(clean)
        if len(ids) >= 48:
            break
    if not ids:
        raise PixivPolicyError("empty Pixiv artwork id list")
    params = [("ids[]", artwork_id) for artwork_id in ids]
    params.extend((("work_category", "illustManga"), ("is_first_page", "0"), ("lang", "zh")))
    return f"https://www.pixiv.net/ajax/user/{clean_user_id}/profile/illusts?{urllib.parse.urlencode(params)}"


def build_ugoira_meta_url(artwork_id: str) -> str:
    clean = str(artwork_id or "").strip()
    if not valid_pixiv_id(clean):
        raise PixivPolicyError("invalid Pixiv artwork id")
    return f"https://www.pixiv.net/ajax/illust/{clean}/ugoira_meta?lang=zh"


def _proxy_image(url: str) -> str:
    if not is_allowed_pixiv_url(url, image_only=True):
        raise PixivPolicyError("invalid image host")
    return image_proxy_url(url)


def _proxy_image_or_empty(url: Any) -> str:
    # Ugoira pages expose no original still image; keep the slot empty instead
    # of failing the whole artwork.
    clean = str(url or "").strip()
    return _proxy_image(clean) if clean else ""


def valid_pixiv_id(value: str) -> bool:
    """Check remote IDs before they become sort keys, cache keys or URL parts."""
    return 1 <= len(value) <= 30 and value.isascii() and value.isdigit()


def web_detail_id(raw: dict[str, Any]) -> str:
    identifier = str(raw.get("illustId") or raw.get("id") or "")
    if not valid_pixiv_id(identifier):
        raise PixivPolicyError("invalid artwork id")
    return identifier


def profile_work_rows(values, requested_ids) -> list[dict]:
    """An omitted summary is unknown, not proof that the indexed ID is invisible."""
    if not isinstance(values, (dict, list)):
        raise PixivPolicyError("Pixiv 画师作品结果格式异常")
    rows = list(values.values()) if isinstance(values, dict) else values
    returned = {str(row.get("id", "")) for row in rows if isinstance(row, dict)}
    if returned - set(requested_ids):
        raise PixivPolicyError("作者作品摘要身份不符")
    if set(requested_ids) - returned:
        raise PixivPolicyError("作者作品摘要尚未完整返回，请重试；当前读取进度已保留")
    return rows


def normalize_detail(
    raw: dict[str, Any],
    pages: list[dict[str, Any]] | Callable[[], list[dict[str, Any]]],
    allow_r18: bool = False,
    *,
    logged_in: bool = False,
    observe_audience: Callable[[str, bool], None] | None = None,
) -> dict[str, Any]:
    restriction = validate_web_artwork(
        raw, allow_r18, detail=True, logged_in=logged_in, observe_audience=observe_audience,
    )
    artwork_id = web_detail_id(raw)
    if callable(pages):
        pages = pages()
    if (not isinstance(pages, list) or not pages
            or any(not isinstance(page, dict) or not isinstance(page.get("urls") or {}, dict) for page in pages)):
        # Page positions are download identities. Reject the whole malformed
        # list rather than dropping rows and shifting the remaining page IDs.
        raise PixivPolicyError("Pixiv 图片页数据格式异常，请重试")
    if _integer_field(raw, "pageCount", len(pages), nullable=True) != len(pages):
        raise PixivPolicyError("Pixiv 图片页数据不完整，请重新读取作品")
    width = max(0, _integer_field(raw, "width", nullable=True))
    height = max(0, _integer_field(raw, "height", nullable=True))
    work_type, ai_generated = artwork_classification(raw)
    tag_rows = (raw.get("tags") or {}).get("tags") if isinstance(raw.get("tags"), dict) else []
    if not isinstance(tag_rows, list):
        tag_rows = []
    page_images = []
    for page in pages:
        urls = page.get("urls") or {}
        page_images.append({
            "width": max(0, _integer_field(page, "width", nullable=True)),
            "height": max(0, _integer_field(page, "height", nullable=True)),
            "regular": _proxy_image_or_empty(urls.get("regular")),
            "original": _proxy_image_or_empty(urls.get("original")),
        })
    qualities = [
        {"id": "original", "label": "动图原始清晰度" if work_type == "ugoira" else "Pixiv 原图", "width": width, "height": height},
        {"id": "regular", "label": "动图标准清晰度（600px）" if work_type == "ugoira" else "Pixiv 常规预览", "width": 0, "height": 0},
    ]
    if work_type == "ugoira":
        formats = [
            {"id": "source", "label": "ZIP 帧包 + 帧延迟 JSON"},
            {"id": "gif", "label": "GIF 动图"},
            {"id": "mp4", "label": "MP4 视频（需本机 FFmpeg）"},
        ]
    else:
        formats = [{"id": "source", "label": "保留源格式（推荐）"}]
    return {
        "id": artwork_id, "restriction": restriction, "loginOnly": bool(raw["isLoginOnly"]), "source": "pixiv",
        "title": str(raw.get("title") or raw.get("illustTitle") or "未命名作品"),
        "artist": str(raw.get("userName") or "未知画师"), "userId": str(raw.get("userId") or ""),
        "tags": [str(row.get("tag")) for row in tag_rows if isinstance(row, dict) and row.get("tag")][:30],
        "pages": len(page_images), "width": width, "height": height,
        "bookmarks": bookmark_count(raw), "date": publication_date(raw.get("createDate")),
        "description": _plain_text(raw.get("description") or raw.get("illustComment")),
        "workType": work_type, "aiGenerated": ai_generated,
        "thumb": page_images[0]["regular"] or page_images[0]["original"],
        "pageImages": page_images, "qualities": qualities, "formats": formats,
    }


def should_retry_status(status: int) -> bool:
    return 500 <= int(status) <= 599


_WINDOWS_DEVICE_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])", re.IGNORECASE | re.ASCII)


def avoid_windows_device_name(name: str) -> str:
    device = name.partition(".")[0].rstrip(" ")
    return f"_{name}" if _WINDOWS_DEVICE_NAME.fullmatch(device) else name


def safe_artwork_stem(title: str, artwork_id: str) -> str:
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '_', str(title)).strip(' ._')
    clean = re.sub(r'_+', '_', clean)[:100]
    return avoid_windows_device_name(f"{clean or 'pixiv'}_{artwork_id}")


def normalize_tag_for_match(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def tag_matcher(groups: tuple[tuple[str, ...], ...]) -> Callable[[list[str]], bool]:
    """Normalize aliases once per query. Match every group against real Pixiv tags."""
    required = [frozenset(map(normalize_tag_for_match, group)) for group in groups]
    if len(required) == 1:
        aliases = required[0]
        return lambda tags: not aliases.isdisjoint(map(normalize_tag_for_match, tags))

    def matches(tags):
        actual = set(map(normalize_tag_for_match, tags))
        return bool(actual) and all(not group.isdisjoint(actual) for group in required)

    return matches


def matches_tag_groups(tags: list[str], groups: tuple[tuple[str, ...], ...]) -> bool:
    return tag_matcher(groups)(tags)


def safe_context_folder_name(kind: str, value: str) -> str:
    prefix = {
        "tags": "tag", "tag": "tag", "author": "author",
        "pid": "pid", "uid": "uid",
    }.get(str(kind), "search")
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '_', str(value or ''))
    clean = re.sub(r"\s+", " ", clean).strip(" ._")[:100].rstrip(" ._") or "未命名"
    if clean.upper() in {"CON", "PRN", "AUX", "NUL", "COM1", "LPT1"}:
        clean = "_" + clean
    return f"{prefix}_{clean}"


def build_download_context(kind: str, value: str) -> dict[str, str]:
    clean_kind = str(kind or "tags").strip().casefold()
    if clean_kind not in {"tags", "author", "pid", "uid"}:
        raise PixivPolicyError("invalid download context")
    clean_value = str(value or "").strip()[:120]
    if not clean_value:
        raise PixivPolicyError("empty download context")
    return {"kind": clean_kind, "value": clean_value, "folder": safe_context_folder_name(clean_kind, clean_value)}


def resolve_download_target(
    root: Path, title: str, artwork_id: str, create_folder: bool,
    *, context: dict[str, str] | None = None, group_artwork: bool = False,
) -> Path:
    root = Path(root)
    if not create_folder:
        return root
    if context:
        folder = str(context.get("folder") or safe_context_folder_name(context.get("kind", "tags"), context.get("value", "")))
        if Path(folder).is_absolute() or any(part in {".", ".."} for part in Path(folder).parts):
            raise PixivPolicyError("invalid download context folder")
        target = root / folder
        return target / safe_artwork_stem(title, artwork_id) if group_artwork else target
    return root / safe_artwork_stem(title, artwork_id)


def safe_download_name(artwork_id: str, page: int, extension: str) -> str:
    if not str(artwork_id).isdigit() or not isinstance(page, int) or page < 0:
        raise ValueError("invalid artwork id or page")
    ext = str(extension).lower().lstrip(".")
    if ext not in {"jpg", "jpeg", "png", "gif", "webp"}:
        raise ValueError("unsupported image extension")
    return f"{artwork_id}_p{page}.{ext}"
