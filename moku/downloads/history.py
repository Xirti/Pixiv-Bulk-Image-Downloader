"""Local successful downloads. No network, credentials, or image copies."""
from __future__ import annotations

import json
import sqlite3
import threading
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path


ReceiptRow = tuple[str, str, str, str]


def receipt_journal_exists(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def create_receipt_table(connection: sqlite3.Connection) -> None:
    connection.execute("""
        CREATE TABLE IF NOT EXISTS completed (
            id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, result TEXT NOT NULL, files TEXT NOT NULL
        )
    """)


class DownloadHistory:
    """Lazy SQLite store; one atomic record() call per committed request.

    A task can publish an artwork in several requests. Its history entry
    follows the saved pages, while recovery receipts stay per request.
    Storage errors propagate so callers can warn without retrying downloads.
    """

    def __init__(self, path: Path, *, max_records: int = 5000):
        if max_records < 1:
            raise ValueError("history limit must be positive")
        self.path = Path(path)
        self.max_records = max_records
        self._lock = threading.RLock()

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=2)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                connection.execute("PRAGMA secure_delete=ON")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version in {0, 1}:
                    connection.execute("BEGIN IMMEDIATE")
                    # Another window may have migrated while this connection
                    # waited. Rebuilding v2 would reset its non-reused IDs.
                    version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in {0, 1, 2}:
                    raise ValueError("unsupported history schema")
                # Non-reused IDs keep stale UI selections from deleting newer
                # records after the last row is removed. Migrate atomically.
                if version != 2:
                    if version == 1:
                        connection.execute("ALTER TABLE downloads RENAME TO downloads_v1")
                    connection.execute("""CREATE TABLE IF NOT EXISTS downloads (
                        id INTEGER PRIMARY KEY AUTOINCREMENT, operation TEXT NOT NULL,
                        completed_at TEXT NOT NULL, artwork_id TEXT NOT NULL,
                        title TEXT NOT NULL, artist TEXT NOT NULL, work_type TEXT NOT NULL,
                        quality TEXT NOT NULL, format TEXT NOT NULL,
                        pages TEXT NOT NULL, files TEXT NOT NULL,
                        UNIQUE(operation, artwork_id)
                    )""")
                    if version == 1:
                        connection.execute("INSERT INTO downloads SELECT * FROM downloads_v1")
                        connection.execute("DROP TABLE downloads_v1")
                    connection.execute("PRAGMA user_version=2")
                yield connection
        finally:
            connection.close()

    def record(self, operation: str, rows: list[dict], *, receipt: ReceiptRow | None = None,
               task_id: str | None = None) -> None:
        if not rows and receipt is None:
            return
        if not isinstance(operation, str) or not 1 <= len(operation) <= 128:
            raise ValueError("invalid history operation")
        completed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self._lock, self._connection() as connection:
            if rows and task_id and not connection.in_transaction:
                connection.execute("BEGIN IMMEDIATE")
            for row in rows:
                self._record_artwork(connection, row, completed_at, operation, task_id)
            if rows:
                connection.execute("""DELETE FROM downloads WHERE id IN
                    (SELECT id FROM downloads ORDER BY id DESC LIMIT -1 OFFSET ?)""", (self.max_records,))
            if receipt is not None:
                create_receipt_table(connection)
                connection.execute("INSERT OR REPLACE INTO completed VALUES (?, ?, ?, ?)", receipt)

    @staticmethod
    def _record_artwork(connection: sqlite3.Connection, row: dict, completed_at: str,
                        operation: str, task_id: str | None) -> None:
        artwork_id = str(row["artworkId"])
        pages, files = row["pages"], row["files"]
        if not artwork_id.isdigit() or len(artwork_id) > 30:
            raise ValueError("invalid history artwork")
        if not pages or len(pages) > 200 or any(type(page) is not int or page < 0 for page in pages):
            raise ValueError("invalid history pages")
        if not files or len(files) > 202 or any(not isinstance(file, str) or not file or len(file) > 32768 for file in files):
            raise ValueError("invalid history files")
        if row["quality"] not in {"regular", "original"} or row["format"] not in {"source", "gif", "mp4"}:
            raise ValueError("invalid history format")

        batch_pages = json.dumps(sorted(set(pages)))
        append = False
        if task_id:
            # Keep the UTC day and actual output settings distinct for statistics.
            key = f"{task_id}:{completed_at[:10]}:{row['quality']}:{row['format']}"
            overlap = connection.execute("""SELECT files FROM downloads
                WHERE operation=? AND artwork_id=? AND EXISTS (
                    SELECT 1 FROM json_each(pages) WHERE value IN (SELECT value FROM json_each(?))
                )""", (key, artwork_id, batch_pages)).fetchone()
            if overlap is None:
                operation = key
                append = True
            elif set(files).issubset(json.loads(overlap["files"])):
                return  # Replayed batch. A fresh copy keeps its own operation.

        # Both columns are non-empty JSON arrays of scalars. Append the new
        # batch without decoding old paths. A fresh ID protects it from stale deletes.
        connection.execute("""INSERT INTO downloads
            (operation, completed_at, artwork_id, title, artist, work_type, quality, format, pages, files)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(operation, artwork_id) DO UPDATE SET
                id=excluded.id, completed_at=excluded.completed_at,
                title=excluded.title, artist=excluded.artist, work_type=excluded.work_type,
                pages=rtrim(downloads.pages, ']') || ',' || substr(excluded.pages, 2),
                files=rtrim(downloads.files, ']') || ',' || substr(excluded.files, 2)
            WHERE ?""", (
            operation, completed_at, artwork_id, str(row.get("title") or "")[:1000],
            str(row.get("artist") or "")[:500], str(row.get("workType") or "illustration")[:30],
            row["quality"], row["format"], batch_pages, json.dumps(files, ensure_ascii=False), append,
        ))

    @contextmanager
    def recovery_journal(self):
        """Open the temporary completion records if this history has any."""
        with self._lock:
            if not receipt_journal_exists(self.path):
                yield None
                return
            with self._connection() as connection:
                if connection.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='completed'"
                ).fetchone() is None:
                    yield None
                    return
                yield connection

    def list(self, *, page: int = 1, per_page: int = 20, query: str = "", include_ids: bool = False) -> dict:
        if type(page) is not int or not 1 <= page <= 100000 or type(per_page) is not int or not 1 <= per_page <= 50:
            raise ValueError("invalid history pagination")
        if not isinstance(query, str) or len(query) > 120:
            raise ValueError("invalid history query")
        result = {"items": [], "total": 0, "page": 1, "pages": 0, "limit": self.max_records}
        with self._lock:
            if not self.path.exists():
                return result
            query = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            where = "WHERE title LIKE ? ESCAPE '\\' OR artist LIKE ? ESCAPE '\\' OR artwork_id LIKE ? ESCAPE '\\'" if query else ""
            params = (f"%{query}%",) * 3 if query else ()
            with self._connection() as connection:
                # A schema migration may already own the transaction. Otherwise
                # keep the count and page rows in the same read snapshot.
                if not connection.in_transaction:
                    connection.execute("BEGIN")
                if include_ids:
                    # A selected record missing on this page may have moved to another one.
                    ids = [row[0] for row in connection.execute(f"SELECT id FROM downloads {where}", params)]
                    total = len(ids)
                    if total > per_page:
                        result["matchingIds"] = ids
                else:
                    total = connection.execute(f"SELECT COUNT(*) FROM downloads {where}", params).fetchone()[0]
                pages = (total + per_page - 1) // per_page
                page = min(page, max(1, pages))
                rows = connection.execute(
                    f"SELECT * FROM downloads {where} ORDER BY id DESC LIMIT ? OFFSET ?",
                    (*params, per_page, (page - 1) * per_page),
                ).fetchall()
                result.update(total=total, page=page, pages=pages)
                if rows and not query:
                    # Bound "clear all" to this snapshot, including on later pages.
                    result["latestId"] = connection.execute("SELECT MAX(id) FROM downloads").fetchone()[0]
                result["items"] = [{
                    "id": row["id"], "completedAt": row["completed_at"], "artworkId": row["artwork_id"],
                    "title": row["title"], "artist": row["artist"], "workType": row["work_type"],
                    "quality": row["quality"], "format": row["format"],
                    "pages": sorted(json.loads(row["pages"])), "files": json.loads(row["files"]),
                } for row in rows]
        return result

    def statistics(self, *, year: int | None = None) -> dict:
        """Aggregate retained successful publications without reading file paths.

        Pages/files count save events; artworks are distinct IDs. Deletion and
        retention affect this view exactly as they affect the history list.
        """
        today = datetime.now(timezone.utc).date()
        if year is not None and (type(year) is not int or not 2000 <= year <= 9998):
            raise ValueError("invalid statistics year")
        rows = []
        with self._lock:
            if self.path.exists():
                with self._connection() as connection:
                    rows = connection.execute("""SELECT artwork_id, artist, work_type,
                        substr(completed_at, 1, 10) AS day,
                        json_array_length(pages) AS page_count,
                        json_array_length(files) AS file_count FROM downloads""").fetchall()
        daily, artists, types = Counter(), Counter(), Counter()
        works = set()
        files = 0
        for row in rows:
            day = date.fromisoformat(row["day"])
            daily[day] += row["page_count"]
            artists[row["artist"] or "未知画师"] += row["page_count"]
            types[row["work_type"]] += row["page_count"]
            works.add(row["artwork_id"])
            files += row["file_count"]
        first, last = min(daily, default=None), max(daily, default=None)
        start = date(year, 1, 1) if year is not None else today - timedelta(days=364)
        days = (date(year + 1, 1, 1) - start).days if year is not None else 365
        return {
            "year": year, "today": today.isoformat(), "limit": self.max_records,
            "years": sorted({day.year for day in daily} | {today.year} | ({year} if year is not None else set()), reverse=True),
            "totals": {"pages": sum(daily.values()), "files": files,
                       "artworks": len(works), "activeDays": len(daily), "records": len(rows)},
            "firstDay": first.isoformat() if first else None,
            "lastDay": last.isoformat() if last else None,
            "calendar": [{"day": (start + timedelta(days=i)).isoformat(),
                          "pages": daily[start + timedelta(days=i)]} for i in range(days)],
            "trend": [{"day": (today - timedelta(days=29-i)).isoformat(),
                       "pages": daily[today - timedelta(days=29-i)]} for i in range(30)],
            "artists": [{"name": name, "pages": count} for name, count in artists.most_common(6)],
            "types": [{"type": kind, "pages": count} for kind, count in types.most_common()],
        }

    def delete(self, ids: list[int]) -> int:
        if (not isinstance(ids, list) or not 1 <= len(ids) <= self.max_records
                or any(type(row_id) is not int or not 1 <= row_id <= 2**63 - 1 for row_id in ids)):
            raise ValueError("invalid history IDs")
        with self._lock:
            if not self.path.exists():
                return 0
            with self._connection() as connection:
                cursor = connection.executemany("DELETE FROM downloads WHERE id=?", ((row_id,) for row_id in set(ids)))
                return cursor.rowcount

    def first_file(self, row_id: int) -> str | None:
        if type(row_id) is not int or not 1 <= row_id <= 2**63 - 1:
            raise ValueError("invalid history ID")
        with self._lock:
            if not self.path.exists():
                return None
            with self._connection() as connection:
                row = connection.execute("SELECT files FROM downloads WHERE id=?", (row_id,)).fetchone()
                return json.loads(row[0])[0] if row else None

    def clear(self, *, through_id: int = 2**63 - 1) -> None:
        if type(through_id) is not int or not 1 <= through_id <= 2**63 - 1:
            raise ValueError("invalid history ID")
        with self._lock:
            if self.path.exists():
                with self._connection() as connection:
                    connection.execute("DELETE FROM downloads WHERE id <= ?", (through_id,))
