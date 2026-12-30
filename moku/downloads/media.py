# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
"""Validate downloaded media before publishing it, without decoding pixels."""
from __future__ import annotations

import zipfile
import zlib
from collections.abc import Callable
from typing import BinaryIO

from moku.pixiv_adapter import PixivPolicyError
from moku.downloads.ugoira import MAX_EXPANDED_BYTES


IMAGE_EXTENSIONS = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/gif": "gif",
    "image/webp": "webp",
}


def image_extension(content_type: str) -> str:
    extension = IMAGE_EXTENSIONS.get(str(content_type or "").split(";", 1)[0].strip().lower())
    if not extension:
        raise PixivPolicyError("不支持的图片格式")
    return extension


def _image_boundary(header: bytes, size: int) -> tuple[str, bytes]:
    if header.startswith(b"\xff\xd8\xff") and size >= 20:
        return "jpg", b"\xff\xd9"
    if header.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") and size >= 57:
        return "png", b"\0\0\0\0IEND\xaeB\x60\x82"
    if header.startswith((b"GIF87a", b"GIF89a")) and size >= 26:
        return "gif", b""
    if header.startswith(b"RIFF") and header[8:16] in (b"WEBPVP8 ", b"WEBPVP8L", b"WEBPVP8X"):
        declared = int.from_bytes(header[4:8], "little") + 8
        chunk = int.from_bytes(header[16:20], "little")
        if 0 < chunk and 20 + chunk + chunk % 2 <= declared <= size:
            return "webp", b""
    raise PixivPolicyError("Pixiv 图片格式无效或数据不完整，请重试")


def _jpeg_scan_start(source: BinaryIO) -> int:
    # EXIF may contain a complete thumbnail. Let the JPEG reader walk the
    # metadata to the main scan, without loading any pixels.
    from PIL import Image

    source.seek(0)
    try:
        with Image.open(source, formats=("JPEG",)):
            return source.tell()
    except (OSError, Image.DecompressionBombError) as exc:
        raise PixivPolicyError("Pixiv JPEG 图片头无效，请重试") from exc


def _verify_gif(source: BinaryIO, header: bytes, size: int, check: Callable[[], None] | None) -> None:
    """Only a trailer between GIF blocks terminates the image."""
    source.seek(13)  # Header and logical screen descriptor.
    next_check = 0

    def read(count: int) -> bytes:
        nonlocal next_check
        if check and source.tell() >= next_check:
            check()
            next_check = source.tell() + 256 * 1024
        data = source.read(count)
        if len(data) != count:
            raise PixivPolicyError("Pixiv GIF 图片数据不完整，请重试")
        return data

    def palette(flags: int) -> None:
        if flags & 0x80:
            read(3 * (2 << (flags & 7)))

    palette(header[10])
    has_image = False
    while True:
        tag = read(1)
        if tag == b";" and has_image and source.tell() == size:
            return
        if tag == b",":
            palette(read(9)[8])  # Local palette in the image descriptor.
            read(1)  # LZW minimum code size.
            has_image = True
        elif tag == b"!":
            read(1)  # Extension label.
        else:
            raise PixivPolicyError("Pixiv GIF 图片数据块无效，请重试")
        # Both extensions and image data end with a zero-length sub-block.
        while count := read(1)[0]:
            read(count)


def verify_download_image(source: BinaryIO, extension: str | None = None, *,
                          check: Callable[[], None] | None = None,
                          frame_size: int | None = None) -> None:
    """Check the image container without decoding pixels. ZIP frames must drain for CRC."""
    if frame_size is None:
        size = source.seek(0, 2)
        source.seek(0)
    else:
        size = frame_size
    if not size:
        raise PixivPolicyError("Pixiv 返回了空图片，请重试")
    header = source.read(20)
    kind, marker = _image_boundary(header, size)
    if extension is not None and extension != kind:
        raise PixivPolicyError("Pixiv 图片格式与响应类型不匹配，请重试")
    if kind == "gif":
        _verify_gif(source, header, size, check)
        if frame_size is None:
            source.seek(0)
        return
    # A file cut immediately after an embedded thumbnail also ends in EOI.
    # Look for the terminator only after the main image's header.
    start = _jpeg_scan_start(source) if kind == "jpg" else len(header)
    if frame_size is None:
        source.seek(size - len(marker))
        if size - len(marker) > start and source.read(len(marker)) == marker:
            source.seek(0)
            return
        source.seek(start)

    # JPEG and PNG can carry extra data after the end marker. Search in bounded
    # blocks only on that slow path or during the ZIP's existing sequential read.
    seen = start
    tail = b""
    last_marker = -1
    while block := source.read(256 * 1024):
        if check is not None:
            check()
        if marker:
            index = block.rfind(marker)
            if index >= 0:
                last_marker = seen + index
            else:
                # A marker can straddle two reads.
                seam = (tail + block[:len(marker)]).rfind(marker)
                if seam >= 0:
                    last_marker = seen - len(tail) + seam
            tail = block[-len(marker):]
        seen += len(block)
    if seen != size or (marker and last_marker <= start):
        raise PixivPolicyError("Pixiv 图片数据不完整，请重试")
    if frame_size is None:
        source.seek(0)


def ugoira_zip_members(source: BinaryIO) -> set[str]:
    if source.read(4) != b"PK\x03\x04":
        raise PixivPolicyError("Pixiv 动图数据不是有效的 ZIP")
    try:
        with zipfile.ZipFile(source) as archive:
            names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
    except zipfile.BadZipFile as exc:
        raise PixivPolicyError("Pixiv 动图数据不是有效的 ZIP") from exc
    entries = set(names)
    if len(names) != len(entries):
        raise PixivPolicyError("Pixiv 动图 ZIP 包含重名文件")
    return entries


def verify_source_frames(source: BinaryIO, check: Callable[[], None]) -> None:
    """Read through each frame's CRC without buffering the expanded archive."""
    remaining = MAX_EXPANDED_BYTES
    try:
        with zipfile.ZipFile(source) as archive:
            for entry in archive.infolist():
                check()
                if entry.is_dir():
                    continue
                if not entry.file_size or entry.flag_bits & 1:
                    raise PixivPolicyError("Pixiv 动图 ZIP 含有空帧或加密帧")
                if entry.file_size > remaining:
                    raise PixivPolicyError("Pixiv 动图 ZIP 展开后超过容量限制")
                remaining -= entry.file_size
                with archive.open(entry) as frame:
                    verify_download_image(frame, frame_size=entry.file_size, check=check)
    except (zipfile.BadZipFile, EOFError, NotImplementedError, zlib.error) as exc:
        raise PixivPolicyError("Pixiv 动图 ZIP 帧校验失败，请重试") from exc
    source.seek(0)
