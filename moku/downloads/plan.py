# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
"""Validate one download request before any detail or image reads."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from moku.downloads.naming import NamingRule, validate_naming_rule
from moku.downloads.publish import reject_reparse_components
from moku.pixiv_adapter import PixivPolicyError, build_download_context, valid_pixiv_id


DOWNLOAD_CHUNK_ARTWORKS = 20
DOWNLOAD_CHUNK_PAGES = 200


def valid_download_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{16,96}", value) is not None


def normalize_download_options(data: dict) -> dict:
    """Share the wire format without adding defaults to stored request identities."""
    if "quality" in data and data["quality"] not in ("original", "regular"):
        raise ValueError("图片质量无效")
    if "ugoiraFormat" in data and data["ugoiraFormat"] not in ("source", "gif", "mp4"):
        raise ValueError("动图下载格式无效")
    root = data.get("saveRoot", "")
    if not isinstance(root, str) or len(root) > 32768 or "\0" in root:
        raise ValueError("保存位置无效")

    flags = ("createFolder", "groupArtworks", "skipExisting")
    for key in flags:
        if key in data and type(data[key]) is not bool:
            raise ValueError(f"{key} 必须是布尔值")
    keys = ("quality", "ugoiraFormat", "saveRoot", *flags)
    result = {key: data[key] for key in keys if key in data}
    if "namingRule" in data:
        result["namingRule"] = validate_naming_rule(data["namingRule"])
    return result


def _pages(raw: object) -> set[int]:
    if not isinstance(raw, list) or not raw:
        raise ValueError("请至少选择一张图片")
    if len(raw) > DOWNLOAD_CHUNK_PAGES:
        raise ValueError(f"单次下载最多处理 {DOWNLOAD_CHUNK_PAGES} 张图片")
    if any(type(page) is not int or page < 0 for page in raw):
        raise ValueError("图片页码无效")
    return set(raw)


def _selection(data: dict, batch: bool) -> dict[str, list[int] | None]:
    if not batch:
        artwork_id = str(data.get("id") or "")
        if not valid_pixiv_id(artwork_id):
            raise ValueError("作品 ID 无效")
        # Omitting pages requests every page. Only a detail can tell how many.
        return {artwork_id: sorted(_pages(data["pages"])) if "pages" in data else None}

    groups = data.get("groups")
    if not isinstance(groups, list) or not 1 <= len(groups) <= DOWNLOAD_CHUNK_ARTWORKS:
        raise ValueError("批量选择范围无效")
    selected: dict[str, set[int]] = {}
    for group in groups:
        if not isinstance(group, dict):
            raise ValueError("批量作品格式无效")
        artwork_id = str(group.get("id") or "")
        if not valid_pixiv_id(artwork_id):
            raise ValueError("作品或图片页码无效")
        selected.setdefault(artwork_id, set()).update(_pages(group.get("pages")))
    if sum(map(len, selected.values())) > DOWNLOAD_CHUNK_PAGES:
        raise ValueError(f"单次下载最多处理 {DOWNLOAD_CHUNK_PAGES} 张图片")
    return {artwork_id: sorted(pages) for artwork_id, pages in selected.items()}


@dataclass(frozen=True)
class DownloadPlan:
    batch: bool
    groups: dict[str, list[int] | None]
    root: Path
    quality: str
    ugoira_format: str
    create_folder: bool
    group_artworks: bool
    skip_existing: bool
    context: dict[str, str] | None
    naming_rule: NamingRule | None
    history_task: str | None = None

    @classmethod
    def from_request(cls, data: dict, *, batch: bool, default_root: Path) -> DownloadPlan:
        # The session has already verified a queued request against its saved task.
        # Direct downloads have no queue entry and cannot share its history key.
        history_task = data.get("queueId")
        if "directId" in data:
            if history_task is not None or not valid_download_id(data["directId"]):
                raise ValueError("下载任务编号无效")
            history_task = "direct:" + data["directId"]
        groups = _selection(data, batch)
        options = normalize_download_options(data)
        create_folder = options.get("createFolder", True)
        context = data.get("context")
        if context is not None or (batch and create_folder):
            if not isinstance(context, dict):
                raise ValueError("下载目录上下文无效")
            try:
                context = build_download_context(context.get("kind"), context.get("value"))
            except PixivPolicyError as exc:
                raise ValueError("下载目录上下文无效") from exc

        raw = options.get("saveRoot", "").strip()
        root = Path(raw).expanduser() if raw else default_root
        if not root.is_absolute():
            raise ValueError("保存位置必须是绝对路径")
        root = reject_reparse_components(root, "保存根目录不能是链接或重解析点")
        if not root.is_dir():
            raise ValueError("保存根目录不存在或不是文件夹")
        return cls(
            batch=batch, groups=groups, root=root, context=context, history_task=history_task,
            quality=options.get("quality", "original"), ugoira_format=options.get("ugoiraFormat", "source"),
            create_folder=create_folder, group_artworks=options.get("groupArtworks", False),
            skip_existing=options.get("skipExisting", True), naming_rule=options.get("namingRule"),
        )
