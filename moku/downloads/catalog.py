"""Index actual downloaded artifacts, independently of removable history."""
from __future__ import annotations

import json
import logging
import os
import re
import sqlite3
import stat
import threading
from contextlib import contextmanager
from pathlib import Path


LOG = logging.getLogger(__name__)


class StaleArtifactError(OSError):
    """The indexed file is no longer a usable download."""


class CatalogSchemaError(ValueError):
    """The local download index was written in an unsupported format."""


def _archive_pair(archive: Path, manifest: Path) -> bool:
    if archive.suffix.lower() != ".zip" or manifest.suffix.lower() != ".json":
        return False
    if manifest == archive.with_suffix(".frames.json"):
        return True
    # Older publishers numbered each file separately: a (1).zip and
    # a.frames (2).json. Only the two entries recorded together are considered.
    collision = r" \([1-9][0-9]{0,4}\)$"
    stem = re.sub(collision, "", archive.stem)
    companion = re.sub(collision, "", manifest.stem)
    return companion == stem + ".frames"


def artifact_file_state(path: Path, checked_directories: set[Path] | None = None) -> dict:
    """Snapshot a regular artifact without following directory or file links."""
    path = Path(os.path.abspath(path))
    # Never turn an unreadable directory into an apparent missing file.
    current = Path(path.anchor)
    if path == current:
        raise StaleArtifactError("索引路径不是普通文件")
    for part in path.parts[1:]:
        current /= part
        if current != path and checked_directories is not None and current in checked_directories:
            continue
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
            raise OSError("下载目录包含链接，请重新选择保存位置")
        if current != path and checked_directories is not None and stat.S_ISDIR(info.st_mode):
            checked_directories.add(current)
    if not stat.S_ISREG(info.st_mode):
        raise StaleArtifactError("下载文件已变为非普通文件")
    if not info.st_size:
        raise StaleArtifactError("下载文件为空")
    return {"path": str(path), "size": info.st_size, "mtime": info.st_mtime_ns}


class LocalCatalog:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=2)
        try:
            with connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in {0, 1}:
                    raise CatalogSchemaError("unsupported catalog schema")
                if version == 0:
                    connection.execute("""CREATE TABLE IF NOT EXISTS artifacts (
                        artwork TEXT NOT NULL, page INTEGER NOT NULL, quality TEXT NOT NULL,
                        format TEXT NOT NULL, directory TEXT NOT NULL, files TEXT NOT NULL,
                        PRIMARY KEY(artwork, page, quality, format, directory)
                    )""")
                    connection.execute("PRAGMA user_version=1")
                yield connection
        finally:
            connection.close()

    @staticmethod
    def _directory(directory: Path) -> str:
        return os.path.normcase(os.path.abspath(directory))

    _file_state = staticmethod(artifact_file_state)

    @staticmethod
    def _decode_files(encoded: str, directory: str, format: str) -> list[dict]:
        """Reject inconsistent index entries before either lookup touches disk."""
        try:
            files = json.loads(encoded)
        except (TypeError, ValueError, RecursionError):
            return []
        if not isinstance(files, list) or len(files) not in (1, 2):
            return []
        paths = []
        for file in files:
            if (not isinstance(file, dict) or set(file) != {"path", "size", "mtime"}
                    or not isinstance(file["path"], str) or "\0" in file["path"]
                    or type(file["size"]) is not int or file["size"] <= 0
                    or type(file["mtime"]) is not int):
                return []
            path = Path(file["path"])
            if not path.is_absolute() or ".." in path.parts or os.path.normcase(path.parent) != directory:
                return []
            paths.append(path)
        if len(paths) == 2:
            return files if format == "source" and _archive_pair(*paths) else []
        suffix = paths[0].suffix.lower()
        if format == "source" and suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
            return files
        if format in {"mp4", "gif"} and suffix == "." + format:
            return files
        return []

    def _present(self, files: list[dict], checked_directories: set[Path] | None = None) -> bool:
        try:
            return bool(files) and all(self._file_state(Path(file["path"]), checked_directories) == file for file in files)
        except (FileNotFoundError, NotADirectoryError, StaleArtifactError):
            return False

    def record(self, artwork: str, pages: list[int], quality: str, format: str,
               directory: Path, files: list[Path], *, animation: bool = False) -> None:
        if (not str(artwork).isdigit() or quality not in {"original", "regular"}
                or format not in {"source", "gif", "mp4"} or not pages
                or any(type(page) is not int or page < 0 for page in pages)
                or (not animation and len(files) != len(pages)) or (animation and pages != [0])):
            raise ValueError("invalid catalog artifacts")
        directory_key = self._directory(directory)
        states = [self._file_state(file) for file in files]
        if not states:
            raise ValueError("empty catalog artifacts")
        rows = [(str(artwork), page, quality, format, directory_key,
                 json.dumps(states if animation else [states[index]], ensure_ascii=False))
                for index, page in enumerate(pages)]
        with self._lock, self._connection() as connection:
            connection.executemany("INSERT OR REPLACE INTO artifacts VALUES (?,?,?,?,?,?)", rows)

    def existing(self, artwork: str, pages: list[int], quality: str, format: str,
                 directory: Path) -> set[int]:
        return set(self.existing_files(artwork, pages, quality, format, directory))

    def existing_files(self, artwork: str, pages: list[int], quality: str, format: str,
                       directory: Path) -> dict[int, list[Path]]:
        if not pages or not self.path.exists():
            return {}
        directory_key = self._directory(directory)
        placeholders = ",".join("?" for _ in pages)
        with self._lock, self._connection() as connection:
            rows = connection.execute(
                f"SELECT page,files FROM artifacts WHERE artwork=? AND page IN ({placeholders})"
                " AND quality=? AND format=? AND directory=? ORDER BY page",
                (str(artwork), *pages, quality, format, directory_key),
            ).fetchall()
        present = {}
        for page, encoded in rows:
            files = self._decode_files(encoded, directory_key, format)
            if self._present(files):
                present[page] = [Path(file["path"]) for file in files]
        return present

    def downloaded_pages(self, artwork: str) -> set[int]:
        """A lightweight artwork indicator across directories and qualities."""
        return self.downloaded_pages_many([artwork])[str(artwork)]

    def downloaded_pages_many(self, artworks: list[str]) -> dict[str, set[int]]:
        ids = list(dict.fromkeys(str(artwork) for artwork in artworks))
        present = {artwork: set() for artwork in ids}
        if not ids or not self.path.exists():
            return present
        with self._lock, self._connection() as connection:
            placeholders = ",".join("?" for _ in ids)
            rows = connection.execute(
                f"SELECT artwork,page,files,directory,format FROM artifacts WHERE artwork IN ({placeholders})"
                " AND quality IN ('original','regular') AND typeof(page)='integer' AND page>=0", ids,
            ).fetchall()
        # Only share parent checks within this indicator query. File metadata is
        # always read again; download deduplication uses the strict uncached path.
        checked_directories: set[Path] = set()
        for artwork, page, encoded, directory, format in rows:
            if page in present[artwork]:
                continue
            try:
                if self._present(self._decode_files(encoded, directory, format), checked_directories):
                    present[artwork].add(page)
            except OSError:
                # Badges are optional. Actual download deduplication still
                # propagates permission and reparse-point errors.
                LOG.warning("无法核验下载目录记录：作品 %s，第 %s 页", artwork, page + 1)
        return present
