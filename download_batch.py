# SPDX-License-Identifier: MIT
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
"""Keep selected pages, published names and both local indexes in the same order."""
from __future__ import annotations

import logging
import secrets
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from download_history import DownloadHistory
from download_pipeline import DownloadSource
from download_plan import DOWNLOAD_CHUNK_PAGES, DownloadPlan
from download_requests import publication_receipt
from file_publish import PublishedFileOwnership, public_saved_files
from local_catalog import CatalogSchemaError, LocalCatalog
from pixiv_adapter import PixivPolicyError, resolve_download_target

if TYPE_CHECKING:
    from server import ArtworkDetail

HTTP_LOG = logging.getLogger("moku.http")


@dataclass
class DownloadGroup:
    detail: ArtworkDetail
    directory: Path
    output_format: str
    pages: list[int]
    skipped_pages: int
    skipped_files: list[str]
    staged: dict[int, list[PublishedFileOwnership]] = field(default_factory=dict)

    def sources(self, index: int, quality: str):
        if not self.pages:
            return
        if self.detail.item.get("workType") == "ugoira":
            yield DownloadSource((index, 0), (self, None, ""), True)
            return
        urls = [self.detail.download_urls[page][quality] for page in self.pages]
        if not all(urls):
            raise PixivPolicyError("所选图片缺少对应清晰度的来源")
        for ordinal, (page, url) in enumerate(zip(self.pages, urls, strict=True)):
            yield DownloadSource((index, ordinal), (self, page, url), False)

    @property
    def files(self) -> list[PublishedFileOwnership]:
        # Each transfer can own more than one file (archive and frame manifest).
        return [file for ordinal in range(len(self.pages)) for file in self.staged[ordinal]]


def select_download(plan: DownloadPlan, detail: ArtworkDetail, catalog: LocalCatalog) -> DownloadGroup:
    item = detail.item
    artwork_id = str(item["id"])
    pages = plan.groups[artwork_id]
    count = len(detail.download_urls)
    if pages is None:
        if count > DOWNLOAD_CHUNK_PAGES:
            raise PixivPolicyError(f"单作品下载最多处理 {DOWNLOAD_CHUNK_PAGES} 张图片")
        pages = list(range(count))
    images = item.get("pageImages")
    if not pages or not isinstance(images, list) or pages[-1] >= min(count, len(images)):
        raise PixivPolicyError("图片页码超出范围")

    directory = resolve_download_target(
        plan.root, str(item.get("title") or ""), artwork_id, plan.create_folder,
        context=plan.context, group_artwork=plan.group_artworks,
    )
    output_format = plan.ugoira_format if item.get("workType") == "ugoira" else "source"
    present = {}
    if plan.skip_existing:
        try:
            present = catalog.existing_files(artwork_id, pages, plan.quality, output_format, directory)
        except (CatalogSchemaError, sqlite3.Error):
            HTTP_LOG.warning("下载目录索引读取失败，将正常下载")
        except OSError as exc:
            raise PixivPolicyError("无法核验已下载文件，请检查原保存文件的访问权限与路径") from exc

    remaining = [page for page in pages if page not in present]
    skipped = [path for page in pages for path in present.get(page, ())]
    return DownloadGroup(
        detail, directory, output_format, remaining, len(pages) - len(remaining),
        public_saved_files(plan.root, skipped),
    )


def finish_download(
    plan: DownloadPlan, groups: list[DownloadGroup], saved: list[str], cleanup_pending: bool,
    *, catalog: LocalCatalog, history: DownloadHistory,
) -> dict:
    """Publication has committed. Metadata failures must not retry a transfer."""
    skipped = sum(group.skipped_pages for group in groups)
    result = {
        "ok": True, "saved": saved,
        "pages": skipped + sum(len(group.pages) for group in groups),
        "skippedPages": skipped,
        "skippedFiles": [path for group in groups for path in group.skipped_files],
        "cleanupPending": cleanup_pending, "catalogWarning": "", "historyWarning": "",
    }
    if plan.batch:
        result["artworks"] = len(groups)
    else:
        result.update(quality=plan.quality, source="pixiv")

    # The publisher assigns collision-free final names on the original handles.
    entries = [(group, [file.final for file in group.files]) for group in groups if group.pages]
    if sum(len(files) for _, files in entries) != len(saved):
        HTTP_LOG.error("published download count does not match the staged selection")
        result["catalogWarning"] = "文件已保存，但下次可能无法跳过这些图片"
        result["historyWarning"] = "文件已保存，但下载历史记录失败"
        return result

    for group, files in entries:
        item = group.detail.item
        try:
            catalog.record(str(item["id"]), group.pages, plan.quality, group.output_format,
                           group.directory, files, animation=item.get("workType") == "ugoira")
        except Exception as exc:
            HTTP_LOG.warning("文件已保存，但下载目录索引写入失败 category=%s", type(exc).__name__)
            result["catalogWarning"] = "文件已保存，但下次可能无法跳过这些图片"
            # A file access failure affects only this artwork. Avoid repeating
            # a database failure (including the SQLite busy timeout) per group.
            if not isinstance(exc, OSError):
                break

    try:
        rows = []
        for group, files in entries:
            item = group.detail.item
            rows.append({
                "artworkId": item["id"], "title": item.get("title"), "artist": item.get("artist"),
                "workType": item.get("workType"), "pages": group.pages,
                "quality": plan.quality, "format": group.output_format,
                "files": [str(file) for file in files],
            })
        receipt = publication_receipt(result, plan.root)
        history.record(secrets.token_hex(24), rows, receipt=receipt)
    except Exception:
        HTTP_LOG.warning("文件已保存，但下载历史写入失败")
        result["historyWarning"] = "文件已保存，但下载历史记录失败"
    return result
