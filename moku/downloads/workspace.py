"""Small durable basket and paused download queue, with no image URLs."""
from __future__ import annotations

import hashlib
import json
import logging
import re
import secrets
import sqlite3
import threading
from collections.abc import Sequence
from contextlib import contextmanager, closing
from pathlib import Path
from moku.downloads.plan import DOWNLOAD_CHUNK_ARTWORKS, DOWNLOAD_CHUNK_PAGES, normalize_download_options
from moku.pixiv_adapter import CONTENT_MODES, CONTENT_RESTRICTIONS, RESTRICTED_CONTENT, valid_pixiv_id


class TaskConflictError(ValueError):
    pass


BASKET_PAGE_LIMIT = 1000
BASKET_RECEIPT_REVISIONS = 1024
TASK_LIMIT = 20


class BasketRevisionConflict(ValueError):
    def __init__(self, *, receipt_expired=False):
        super().__init__("无法确认上次的选择是否已保存，请重新打开采集篮核对。" if receipt_expired
                         else "采集篮已在另一个窗口更新，请重试保存")
        self.receipt_expired = receipt_expired


class WorkspaceCapacityError(ValueError):
    pass


def account_scope(identity: str) -> str:
    return "account:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


class TaskCapacityError(ValueError):
    def __init__(self, own_count: int, other_count: int):
        super().__init__(f"未完成任务已满（最多 {TASK_LIMIT} 项）")
        self.own_count = own_count
        self.other_count = other_count


def _integer(value, low: int, high: int) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ValueError("invalid queue number")
    return value


def _id(value) -> str:
    if not isinstance(value, str) or not valid_pixiv_id(value):
        raise ValueError("invalid artwork ID")
    return value


def _request_id(value) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{16,96}", value):
        raise ValueError("invalid task ID")
    return value


def _task_header(task_id: str, raw: str) -> dict:
    header = json.loads(raw)
    if not isinstance(header, dict) or header.get("id") != task_id:
        raise ValueError("invalid stored task identity")
    _integer(header.get("revision", 0), 0, 2147483647)
    return header


def _context(value) -> dict:
    if value is None:
        return {"kind": "tags", "value": "原创"}
    if (not isinstance(value, dict) or set(value) != {"kind", "value"}
            or value["kind"] not in ("tags", "pid", "uid", "author")
            or not isinstance(value["value"], str) or not 1 <= len(value["value"]) <= 500):
        raise ValueError("invalid task context")
    return dict(value)


def _pages(value, maximum=1000) -> list[int]:
    if not isinstance(value, list) or not 1 <= len(value) <= maximum:
        raise ValueError("invalid queue pages")
    return sorted({_integer(page, 0, 1000000) for page in value})


def _options(value, *, single=False) -> dict:
    if not isinstance(value, dict):
        raise ValueError("invalid queue options")
    result = normalize_download_options(value)
    if single:
        result["id"] = _id(value.get("id"))
        result["pages"] = _pages(value.get("pages"))
        if "context" in value:
            result["context"] = _context(value["context"])
    if result.keys() != value.keys():
        raise ValueError("invalid queue options")
    return result


def _normalize_chunk(raw) -> dict:
    if (not isinstance(raw, dict) or not isinstance(raw.get("groups"), list)
            or not 1 <= len(raw["groups"]) <= DOWNLOAD_CHUNK_ARTWORKS):
        raise ValueError("invalid queue groups")
    groups = [{"id": _id(group.get("id")), "pages": _pages(group.get("pages"), DOWNLOAD_CHUNK_PAGES)}
              for group in raw["groups"] if isinstance(group, dict)]
    count = sum(len(group["pages"]) for group in groups)
    if len(groups) != len(raw["groups"]) or not 1 <= count <= DOWNLOAD_CHUNK_PAGES:
        raise ValueError("invalid queue size")
    return {"groups": groups, "pageCount": count, "requestId": _request_id(raw.get("requestId")),
            "context": _context(raw.get("context"))}


def _check_selection(key: str, task: dict, completed_chunks=()) -> None:
    """A batch can remove only pages belonging to its original selection."""
    if not isinstance(key, str) or len(key) > 100000:
        raise ValueError("invalid progress identity")
    groups = json.loads(key)
    if not isinstance(groups, list) or len(groups) > 1000:
        raise ValueError("invalid progress identity")
    selected = set()
    for group in groups:
        if not isinstance(group, dict) or set(group) != {"id", "pages"}:
            raise ValueError("invalid progress identity")
        artwork = _id(group["id"])
        selected.update((artwork, page) for page in _pages(group["pages"]))
    chunks = task["remainingChunks"]
    saved = task["savedCount"]
    expected_pages = saved + sum(chunk["pageCount"] for chunk in chunks)
    if saved < task["completedBatches"] or len(selected) != expected_pages or expected_pages > 1000:
        raise ValueError("selection size does not match the queued pages")
    # Incoming edits carry only the remaining batches. On disk, every saved
    # page must also be accounted for by a retained receipt or checkpoint.
    for chunk in (*completed_chunks, *chunks):
        for group in chunk["groups"]:
            for page in group["pages"]:
                identity = (group["id"], page)
                if identity not in selected:
                    raise ValueError("selection does not match the queued pages")
                selected.remove(identity)
    if len(completed_chunks) == task["completedBatches"] and selected:
        raise ValueError("selection includes pages outside the original batches")


def normalize_task(value: dict) -> dict:
    if not isinstance(value, dict) or value.get("kind") not in ("single", "batch"):
        raise ValueError("invalid queue task")
    kind = value["kind"]
    policy = value.get("chunkPolicy")
    if policy is not None and policy != "animation-artwork-v1":
        raise ValueError("invalid queue chunk policy")
    options = value.get("taskOptions")
    if kind == "single":
        if not isinstance(options, dict) or set(options) != {"endpoint", "body"} or options["endpoint"] != "/api/pixiv/download":
            raise ValueError("invalid queue endpoint")
        options = {"endpoint": options["endpoint"], "body": _options(options["body"], single=True)}
    else:
        options = _options(options)
    raw_chunks = value.get("remainingChunks")
    if not isinstance(raw_chunks, list) or not 1 <= len(raw_chunks) <= 1000:
        raise ValueError("invalid queue chunks")
    chunks = [_normalize_chunk(raw) for raw in raw_chunks]
    if kind == "single":
        for chunk in chunks:
            groups = chunk["groups"]
            if len(groups) != 1 or groups[0]["id"] != options["body"]["id"]:
                raise ValueError("invalid single queue groups")
    if len({chunk["requestId"] for chunk in chunks}) != len(chunks):
        raise ValueError("duplicate chunk ID")
    if sum(chunk["pageCount"] for chunk in chunks) > 1000:
        raise ValueError("queue exceeds 1000 pages")
    completed = _integer(value.get("completedBatches", 0), 0, 1000)
    total = _integer(value.get("totalBatches"), 1, 1000)
    if completed + len(chunks) != total:
        raise ValueError("invalid queue progress")
    failure = value.get("conversionFailure")
    if failure is not None:
        if (not isinstance(failure, dict) or set(failure) != {"artworkId", "code"}
                or not isinstance(failure["code"], str) or not re.fullmatch(r"[a-z_]{1,40}", failure["code"])):
            raise ValueError("invalid conversion failure")
        failure = {"artworkId": _id(failure["artworkId"]), "code": failure["code"]}
    task = {**({"conversionFailure": failure} if failure is not None else {}),
            **({"chunkPolicy": policy} if policy is not None else {}),
            "id": _request_id(value.get("id")), "kind": kind, "taskOptions": options,
            "revision": _integer(value.get("revision", 0), 0, 2147483647),
            "remainingChunks": chunks, "completedBatches": completed, "totalBatches": total,
            "savedCount": _integer(value.get("savedCount", 0), 0, 1000),
            "fileCount": _integer(value.get("fileCount", 0), 0, 2000),
            "skippedCount": _integer(value.get("skippedCount", 0), 0, 1000),
            "firstSaved": str(value.get("firstSaved") or "")[:32768], "status": "paused"}
    if value.get("selectionKey") is not None:
        _check_selection(value["selectionKey"], task)
        task["selectionKey"] = value["selectionKey"]
    return task


def _check_task_edit(stored: dict, task: dict, *, adjusting: bool) -> None:
    """A retry can refresh request IDs, but only a checkpoint can consume a batch."""
    fixed = ("kind", "chunkPolicy", "selectionKey", "completedBatches", "totalBatches",
             "savedCount", "skippedCount", "fileCount", "firstSaved")
    if any(stored.get(key) != task.get(key) for key in fixed):
        raise TaskConflictError("任务进度或选择已变化，请重新读取任务")
    for old, new in zip(stored["remainingChunks"], task["remainingChunks"], strict=True):
        if old["groups"] != new["groups"] or old["context"] != new["context"]:
            raise TaskConflictError("任务分批内容已变化，请重新读取任务")
    if stored["taskOptions"] != task["taskOptions"]:
        if not adjusting or not stored.get("conversionFailure"):
            raise TaskConflictError("任务参数已在另一个窗口调整，请重新读取任务")
        old = stored["taskOptions"]
        new = task["taskOptions"]
        if task["kind"] == "single":
            old, new = old["body"], new["body"]
        editable = {"quality", "ugoiraFormat"}
        if {k: v for k, v in old.items() if k not in editable} != {k: v for k, v in new.items() if k not in editable}:
            raise TaskConflictError("转换失败后只能调整下载质量与动图格式")


def queued_download_request(task: dict, chunk: dict, scope: str) -> tuple[str, dict]:
    """Rebuild the exact request used for both queue execution and receipt lookup."""
    options = task["taskOptions"]
    if task["kind"] == "single":
        endpoint = options["endpoint"]
        body = {**options["body"], "pages": chunk["groups"][0]["pages"]}
    else:
        endpoint = "/api/pixiv/batch-download"
        body = {**options, "groups": chunk["groups"], "context": chunk["context"]}
    return endpoint, {**body, "requestId": chunk["requestId"], "queueId": task["id"], "scope": scope}


def _visible_basket(rows: list, scope: str, checks: dict | None = None) -> list[dict]:
    public = {row["id"]: row for owner, row in rows if owner == "public"}
    visible = {}
    for owner, row in rows:
        if owner not in {scope, "public"}:
            continue
        shared = public.get(row["id"])
        if owner == "public" or shared is None:
            visible.setdefault(row["id"], row)
            continue
        # Use the shared metadata for display. A shorter summary cannot
        # confirm that this account's extra choices no longer exist.
        pages = sorted(set(row["pages"]) | set(shared["pages"]))
        count = shared["item"]["pages"]
        hidden = [page for page in row["pages"] if page >= count]
        if checks is not None and hidden:
            prior = checks.get(row["id"])
            pending = sorted(set(hidden) | set(prior["pages"] if prior else ()))
            check_input = (scope, row["id"], count, pending, prior["token"] if prior else None)
            token = hashlib.sha256(json.dumps(check_input).encode()).hexdigest()[:32]
            checks[row["id"]] = {"token": token, "pages": pending}
        visible[row["id"]] = {**row, "item": shared["item"],
                              "pages": [page for page in pages if page < count],
                              "archived": row.get("archived", True) or shared.get("archived", True)}
    return list(visible.values())


def _check_basket_capacity(rows: list) -> None:
    # Each account sees all public pages plus only its own extra visible choices.
    public = {row["id"]: row for owner, row in rows if owner == "public"}
    remaining = BASKET_PAGE_LIMIT - sum(len(row["pages"]) for row in public.values())
    extras = {}
    for owner, row in rows:
        if owner == "public":
            continue
        shared = public.get(row["id"])
        if shared is None:
            count = len(row["pages"])
        else:
            limit = shared["item"]["pages"]
            private = set(row["pages"]).difference(shared["pages"])
            count = sum(page < limit for page in private)
        extras[owner] = extras.get(owner, 0) + count
    if max(extras.values(), default=0) > remaining:
        raise WorkspaceCapacityError("共享采集篮容量不足，请减少公开作品的选择后重试")


def _preserve_basket_ownership(rows: list, previous: list, scope: str) -> list:
    owned = {row["id"]: row for owner, row in previous if owner == scope and scope != "public"}
    public = {row["id"]: row for owner, row in previous if owner == "public"}
    result = []
    for owner, row in rows:
        private = owned.get(row["id"])
        if owner != "public" or private is None:
            result.append((owner, row))
            continue
        # Public metadata must not promote this account's existing private choices.
        selected, private_pages = set(row["pages"]), set(private["pages"])
        shared = public.get(row["id"])
        hidden = {page for page in private_pages if shared and page >= shared["item"]["pages"]}
        kept_private = sorted((selected & private_pages) | hidden)
        if kept_private:
            metadata = private["item"] if hidden else row["item"]
            result.append((scope, {**row, "item": metadata, "pages": kept_private, "context": private["context"],
                                   "resultPage": private["resultPage"]}))
        shared_pages = set(shared["pages"]) if shared else set()
        kept_public = sorted((selected - private_pages) | (selected & shared_pages))
        if kept_public:
            origin = shared or {"context": {"kind": "pid", "value": row["id"]}, "resultPage": 1}
            result.append(("public", {**row, "pages": kept_public, "context": origin["context"],
                                      "resultPage": origin["resultPage"]}))
    return result + [(owner, row) for owner, row in previous if owner not in {scope, "public"}]


class WorkspaceStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._verified_selections: dict[str, bytes] = {}

    @contextmanager
    def _connection(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=2)
        try:
            with connection:
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version == 2:
                    # Earlier v2 releases lack some later tables and triggers.
                    required = {
                        "basket", "tasks", "recent", "basket_page_checks", "task_removals",
                        "task_chunks", "web_workspace_owners", "basket_receipts", "recent_writers",
                        "recent_identity", "prune_basket_checks_INSERT", "prune_basket_checks_UPDATE",
                        "recent_identity_INSERT", "recent_identity_UPDATE",
                    }
                    present = {row[0] for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type IN ('table','trigger')")}
                    if required.issubset(present):
                        yield connection
                        return
                # Only bootstrap or repair a legacy schema under a writer reservation.
                connection.execute("BEGIN IMMEDIATE")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version not in {0, 1, 2}:
                    raise ValueError("unsupported workspace schema")
                if version == 1:
                    backup=self.path.with_name(self.path.stem+".v1-backup.sqlite3")
                    if backup.exists():
                        with closing(sqlite3.connect(backup.resolve().as_uri() + "?mode=ro", uri=True)) as saved:
                            backup_version = saved.execute("PRAGMA user_version").fetchone()[0]
                            backup_tables = {row[0] for row in saved.execute(
                                "SELECT name FROM sqlite_master WHERE type='table'")}
                            if (backup_version != 1 or not {"basket", "tasks", "recent"}.issubset(backup_tables)
                                    or saved.execute("PRAGMA quick_check").fetchall() != [("ok",)]):
                                raise sqlite3.DatabaseError("invalid workspace v1 backup")
                    else:
                        temporary = backup.with_name(backup.name + "." + secrets.token_hex(8) + ".tmp")
                        temporary.touch(exist_ok=False)
                        try:
                            # A separate reader copies the committed v1 snapshot
                            # while this connection reserves the migration writer.
                            with (
                                closing(sqlite3.connect(self.path)) as original,
                                closing(sqlite3.connect(temporary)) as destination,
                            ):
                                original.backup(destination)
                            temporary.replace(backup)
                        finally:
                            temporary.unlink(missing_ok=True)
                if version == 0:
                    connection.execute("CREATE TABLE IF NOT EXISTS basket (singleton INTEGER PRIMARY KEY, revision INTEGER NOT NULL, payload TEXT NOT NULL)")
                    connection.execute("CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, scope TEXT NOT NULL, payload TEXT NOT NULL)")
                    connection.execute("CREATE TABLE IF NOT EXISTS recent (singleton INTEGER PRIMARY KEY, payload TEXT NOT NULL)")
                    connection.execute("PRAGMA user_version=1")
                connection.execute("""CREATE TABLE IF NOT EXISTS basket_page_checks (
                    scope TEXT NOT NULL, artwork TEXT NOT NULL, token TEXT NOT NULL, pages TEXT NOT NULL,
                    PRIMARY KEY(scope,artwork))""")
                # Retain only task identities so a lost initial-save reply
                # cannot turn a removed task into a new create operation.
                connection.execute("CREATE TABLE IF NOT EXISTS task_removals (id TEXT PRIMARY KEY) WITHOUT ROWID")
                connection.execute("CREATE TABLE IF NOT EXISTS task_chunks (task_id TEXT NOT NULL, ordinal INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(task_id,ordinal)) WITHOUT ROWID")
                connection.execute("CREATE TABLE IF NOT EXISTS web_workspace_owners (legacy_scope TEXT PRIMARY KEY, account_scope TEXT NOT NULL)")
                connection.execute("""CREATE TABLE IF NOT EXISTS basket_receipts (
                    request_id TEXT PRIMARY KEY, scope TEXT NOT NULL, revision INTEGER NOT NULL, fingerprint TEXT NOT NULL
                ) WITHOUT ROWID""")
                connection.execute("""CREATE TABLE IF NOT EXISTS recent_writers (
                    writer TEXT PRIMARY KEY, scope TEXT NOT NULL, sequence INTEGER NOT NULL, fingerprint TEXT NOT NULL
                ) WITHOUT ROWID""")
                # Keep the v2.1.9 payload readable and invalidate its row
                # identities when that version replaces or updates the list.
                connection.execute("""CREATE TABLE IF NOT EXISTS recent_identity (
                    singleton INTEGER PRIMARY KEY, generation TEXT NOT NULL, ids TEXT)""")
                for event in ("INSERT", "UPDATE"):
                    # Old windows also replace the basket. Retire the check in the same
                    # transaction that removes the work, before its ID can be selected again.
                    connection.execute(f"""CREATE TRIGGER IF NOT EXISTS prune_basket_checks_{event}
                        AFTER {event} ON basket WHEN EXISTS (SELECT 1 FROM basket_page_checks) BEGIN
                        DELETE FROM basket_page_checks WHERE NOT EXISTS (
                            SELECT 1 FROM json_each(NEW.payload) AS entry
                            WHERE json_extract(entry.value,'$[1].id') = basket_page_checks.artwork
                            AND json_extract(entry.value,'$[0]') IN (basket_page_checks.scope,'public'));
                        END""")
                    connection.execute(f"""CREATE TRIGGER IF NOT EXISTS recent_identity_{event}
                        AFTER {event} ON recent BEGIN
                            INSERT OR REPLACE INTO recent_identity VALUES (1, lower(hex(randomblob(16))), NULL);
                        END""")
                if version != 2:
                    connection.execute("PRAGMA user_version=2")
                connection.commit()
                yield connection
        finally:
            connection.close()

    def confirmed_web_scope(self, legacy_scope: str) -> str | None:
        with self._lock, self._connection() as db:
            row = db.execute("SELECT account_scope FROM web_workspace_owners WHERE legacy_scope=?",
                             (legacy_scope,)).fetchone()
            return row[0] if row else None

    def prior_web_scopes(self, scope: str) -> tuple[str, ...]:
        if scope == "public" or not self.path.is_file():
            return ()
        with self._lock, self._connection() as db:
            return tuple(row[0] for row in db.execute(
                "SELECT legacy_scope FROM web_workspace_owners WHERE account_scope=?", (scope,)))

    def confirm_web_scope(self, legacy_scope: str, scope: str) -> None:
        with self._lock, self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            existing = db.execute("SELECT account_scope FROM web_workspace_owners WHERE legacy_scope=?",
                                  (legacy_scope,)).fetchone()
            if existing:
                if existing[0] != scope:
                    raise TaskConflictError("网页版登录了另一个账号，请重新登录。")
                return

            basket = db.execute("SELECT revision,payload FROM basket WHERE singleton=1").fetchone()
            revision, entries = (basket[0], json.loads(basket[1])) if basket else (0, [])
            owned = {row["id"]: row for owner, row in entries if owner == scope}
            updated = [(owner, row) for owner, row in entries if owner != legacy_scope]
            for owner, row in entries:
                if owner != legacy_scope:
                    continue
                current = owned.get(row["id"])
                if current is None:
                    updated.append((scope, row))
                else:
                    pages = set(current["pages"]) | set(row["pages"])
                    count = min(current["item"]["pages"], row["item"]["pages"])
                    current["pages"] = sorted(page for page in pages if page < count)
                    disputed = pages.difference(current["pages"])
                    if disputed:
                        current["item"]["pages"] = count
                        prior = db.execute("SELECT pages FROM basket_page_checks WHERE scope=? AND artwork=?",
                                           (scope, row["id"])).fetchone()
                        if prior:
                            disputed.update(json.loads(prior[0]))
                        db.execute("INSERT OR REPLACE INTO basket_page_checks VALUES(?,?,?,?)",
                                   (scope, row["id"], secrets.token_hex(16), json.dumps(sorted(disputed))))
                    current["archived"] = current.get("archived", True) or row.get("archived", True)
            db.execute("INSERT OR REPLACE INTO basket VALUES(1,?,?)",
                       (revision + 1, json.dumps(updated, ensure_ascii=False)))
            recent = self._read_recent(db)
            if any(owner == legacy_scope for owner, _, _ in recent):
                merged = []
                for owner, item, identity in recent:
                    owner = scope if owner == legacy_scope else owner
                    if not any(old_owner == owner and old == item for old_owner, old, _ in merged):
                        merged.append((owner, item, identity))
                self._write_recent(db, merged)
            db.execute("UPDATE tasks SET scope=? WHERE scope=?", (scope, legacy_scope))
            db.execute("UPDATE recent_writers SET scope=? WHERE scope=?", (scope, legacy_scope))
            db.execute("UPDATE basket_receipts SET scope=? WHERE scope=?", (scope, legacy_scope))
            db.execute("INSERT INTO web_workspace_owners VALUES(?,?)", (legacy_scope, scope))

    @contextmanager
    def _write(self, scope: str):
        with self._lock, self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM web_workspace_owners WHERE legacy_scope=?", (scope,)).fetchone():
                raise TaskConflictError("账号数据已更新，请刷新。")
            yield connection

    def basket_work_types(self, scope: str) -> dict[str, str | None]:
        """Legacy batch migration needs no task history or recent searches."""
        with self._lock, self._connection() as db:
            saved = db.execute("SELECT payload FROM basket WHERE singleton=1").fetchone()
        if not saved:
            return {}
        return {row["id"]: row["item"].get("workType") for row in _visible_basket(json.loads(saved[0]), scope)}

    def load(self, scope: str) -> dict:
        result = {"basket": [], "revision": 0, "tasks": [], "recent": [], "scope": scope}
        with self._lock:
            if not self.path.exists():
                return result
            with self._connection() as connection:
                # Header, chunks and workspace sections belong to one snapshot,
                # including while another process updates this database.
                connection.execute("BEGIN")
                row = connection.execute("SELECT revision,payload FROM basket WHERE singleton=1").fetchone()
                if row:
                    result["revision"] = row[0]
                    checks = self._stored_page_checks(connection, scope)
                    result["basket"] = _visible_basket(json.loads(row[1]), scope, checks)
                    if checks:
                        result["basketPageChecks"] = checks
                for task_id, raw in connection.execute("SELECT id,payload FROM tasks WHERE scope=? ORDER BY rowid", (scope,)):
                    header = _task_header(_request_id(task_id), raw)
                    try:
                        result["tasks"].append(self._expand_task(connection, header))
                    except (ValueError, RecursionError) as error:
                        # Only an identifiable, versioned task can be offered for removal.
                        # Never expose a partial queue to a caller that could resume it.
                        unavailable = {"id": task_id, "revision": header.get("revision", 0)}
                        result.setdefault("unavailableTasks", []).append(unavailable)
                        logging.getLogger(__name__).warning("Cannot resume download %s: %s", task_id, error)
                result["recent"] = self._visible_recent(self._read_recent(connection), scope)
        return result

    @staticmethod
    def _stored_page_checks(db, scope):
        return {artwork: {"token": token, "pages": json.loads(pages)} for artwork, token, pages in
                db.execute("SELECT artwork,token,pages FROM basket_page_checks WHERE scope=?", (scope,))}

    @staticmethod
    def _read_recent(connection):
        row = connection.execute("""SELECT r.payload, COALESCE(i.generation, 'legacy'), i.ids
                                    FROM recent r LEFT JOIN recent_identity i USING (singleton)
                                    WHERE r.singleton=1""").fetchone()
        if row is None:
            return []
        payload, generation, ids = row
        entries = json.loads(payload)
        if ids is None:
            ids = [hashlib.sha256(f"{generation}:{index}:{payload}".encode("utf-8")).hexdigest()[:32]
                   for index in range(len(entries))]
        else:
            ids = json.loads(ids)
        return [(owner, item, identity) for (owner, item), identity in zip(entries, ids, strict=True)]

    @staticmethod
    def _write_recent(connection, entries):
        connection.execute("INSERT OR REPLACE INTO recent VALUES (1,?)",
                           (json.dumps([(owner, item) for owner, item, _ in entries], ensure_ascii=False),))
        connection.execute("UPDATE recent_identity SET ids=? WHERE singleton=1",
                           (json.dumps([identity for _, _, identity in entries]),))

    @staticmethod
    def _visible_recent(entries, scope):
        return [{**item, "id": identity} for owner, item, identity in entries if owner in {scope, "public"}]

    def change_recent(self, scope, action, *, search=None, identities=None, writer=None, sequence=None):
        if action not in ("remember", "remove", "clear"):
            raise ValueError("invalid recent action")
        if action == "remember":
            value = self._recent_search(search, scope)
        elif (not isinstance(identities, list) or not 1 <= len(identities) <= 8
              or any(not isinstance(identity, str) or not re.fullmatch(r"[0-9a-f]{32}", identity)
                     for identity in identities)):
            raise ValueError("invalid recent identities")
        if writer is not None or sequence is not None:
            writer = _request_id(writer)
            _integer(sequence, 1, 2**53 - 1)
            fingerprint = hashlib.sha256(json.dumps([action, search, identities], sort_keys=True).encode()).hexdigest()
        with self._write(scope) as connection:
            entries = self._read_recent(connection)
            if writer is not None:
                previous = connection.execute("SELECT scope,sequence,fingerprint FROM recent_writers WHERE writer=?", (writer,)).fetchone()
                if previous:
                    if previous[0] != scope or (previous[1] == sequence and previous[2] != fingerprint):
                        raise TaskConflictError("最近搜索操作编号冲突")
                    if previous[1] >= sequence:
                        return self._visible_recent(entries, scope)
                connection.execute("INSERT OR REPLACE INTO recent_writers VALUES(?,?,?,?)", (writer, scope, sequence, fingerprint))
            if action == "remember":
                owner = "public" if value["filters"]["mode"] == "safe" else scope
                entries = [(owner, value, secrets.token_hex(16)),
                           *(entry for entry in entries if entry[:2] != (owner, value))][:8]
                self._write_recent(connection, entries)
            else:
                retained = [entry for entry in entries
                            if entry[0] not in {scope, "public"} or entry[2] not in identities]
                if retained != entries:
                    self._write_recent(connection, retained)
                entries = retained
            return self._visible_recent(entries, scope)

    @staticmethod
    def _recent_search(value, scope):
        if not isinstance(value, dict) or set(value) != {"tag", "filters"}:
            raise ValueError("invalid recent search")
        tag, filters = value["tag"], value["filters"]
        if not isinstance(tag, str) or not 1 <= len(tag) <= 500 or not isinstance(filters, dict):
            raise ValueError("invalid recent search")
        if set(filters) != {"mode", "workType", "includeAi", "fuzzy", "startDate", "endDate"}:
            raise ValueError("invalid recent filters")
        if (not isinstance(filters["mode"], str) or filters["mode"] not in CONTENT_MODES or filters["workType"] not in ("all", "illustration", "manga", "ugoira")
                or type(filters["includeAi"]) is not bool or type(filters["fuzzy"]) is not bool
                or any(not isinstance(filters[key], str) or not re.fullmatch(r"(?:\d{4}-\d{2}-\d{2})?", filters[key]) for key in ("startDate", "endDate"))):
            raise ValueError("invalid recent filters")
        if scope == "public" and filters["mode"] != "safe":
            raise ValueError("restricted search needs account")
        return value

    def save_basket(self, rows: list[dict], scope: str, *, revision: int, request_id=None) -> int:
        _integer(revision, 0, 2**63 - 2)
        if not isinstance(rows, list) or len(rows) > BASKET_PAGE_LIMIT:
            raise ValueError("invalid basket")
        normalized, total, ids = [], 0, set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("item"), dict):
                raise ValueError("invalid basket item")
            artwork = _id(row.get("id"))
            if artwork in ids:
                raise ValueError("duplicate basket item")
            ids.add(artwork)
            pages = _pages(row.get("pages"))
            raw = row["item"]
            count = _integer(raw.get("pages"), 1, 1000001)
            restriction = raw.get("restriction", "safe")
            if pages[-1] >= count or restriction not in CONTENT_RESTRICTIONS.values():
                raise ValueError("invalid basket pages")
            login_only = raw.get("loginOnly", False)
            if type(login_only) is not bool:
                raise ValueError("invalid basket visibility")
            needs_account = login_only or restriction in RESTRICTED_CONTENT
            if needs_account and scope == "public":
                raise ValueError("restricted basket needs account")
            work_type = raw.get("workType")
            tags = raw.get("tags")
            # Persist metadata only. Thumbnails get fresh permissions on entry.
            item = {"id": artwork, "source": "pixiv", "pages": count,
                    "title": str(raw.get("title") or "未命名作品")[:1000],
                    "artist": str(raw.get("artist") or "未知画师")[:500],
                    "restriction": restriction,
                    "workType": work_type if work_type in ("illustration", "manga", "ugoira") else "illustration",
                    "tags": [str(tag)[:100] for tag in tags[:30]] if isinstance(tags, list) else [],
                    "bookmarks": None}
            if login_only:
                item["loginOnly"] = True
            normalized.append((scope if needs_account else "public", {
                "id": artwork, "item": item, "pages": pages, "context": _context(row.get("context")),
                "resultPage": _integer(row.get("resultPage", 1), 1, 100000), "archived": bool(row.get("archived", True))}))
            total += len(pages)
        if total > BASKET_PAGE_LIMIT:
            raise WorkspaceCapacityError(f"采集篮容量为 {BASKET_PAGE_LIMIT} 张，请取消部分选择后重试")
        if request_id is not None:
            request_id = _request_id(request_id)
            fingerprint = hashlib.sha256(json.dumps(rows, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        with self._write(scope) as connection:
            if request_id is not None:
                receipt = connection.execute(
                    "SELECT scope,revision,fingerprint FROM basket_receipts WHERE request_id=?", (request_id,)
                ).fetchone()
                if receipt is not None:
                    if receipt != (scope, revision + 1, fingerprint):
                        raise TaskConflictError("采集篮的内容已更改，请刷新。")
                    return receipt[1]
            old = connection.execute("SELECT revision,payload FROM basket WHERE singleton=1").fetchone()
            current_revision = old[0] if old else 0
            if current_revision != revision:
                raise BasketRevisionConflict(receipt_expired=request_id is not None and current_revision - revision > BASKET_RECEIPT_REVISIONS)
            previous = json.loads(old[1]) if old else []
            # Without private history the validated basket replaces the public
            # contents directly. Otherwise preserve hidden pages and other owners.
            if any(owner != "public" for owner, _ in previous):
                normalized = _preserve_basket_ownership(normalized, previous, scope)
                _check_basket_capacity(normalized)
            payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
            connection.execute("INSERT OR REPLACE INTO basket VALUES (1,?,?)", (revision + 1, payload))
            checked = connection.execute("SELECT artwork FROM basket_page_checks WHERE scope=?", (scope,))
            obsolete_checks = {artwork for (artwork,) in checked} - ids
            connection.executemany("DELETE FROM basket_page_checks WHERE scope=? AND artwork=?",
                                   ((scope, artwork) for artwork in obsolete_checks))
            if request_id is not None:
                connection.execute("INSERT INTO basket_receipts VALUES (?,?,?,?)",
                                   (request_id, scope, revision + 1, fingerprint))
                connection.execute("DELETE FROM basket_receipts WHERE revision<=?", (revision + 1 - BASKET_RECEIPT_REVISIONS,))
        return revision + 1

    def confirm_basket_pages(self, scope, artwork, token, count):
        artwork, token = _id(artwork), _request_id(token)
        count = _integer(count, 1, 1000001)
        with self._write(scope) as db:
            saved = db.execute("SELECT revision,payload FROM basket WHERE singleton=1").fetchone()
            if not saved:
                return
            revision, payload = saved
            entries = json.loads(payload)
            checks = self._stored_page_checks(db, scope)
            _visible_basket(entries, scope, checks)
            check = checks.get(artwork)
            if check is None or check["token"] != token:
                return
            pending = {page for page in check["pages"] if page < count}
            updated = []
            shared = None
            for owner, row in entries:
                if owner in (scope, "public") and row["id"] == artwork:
                    pages = {page for page in row["pages"] if page < count}
                    if owner == scope:
                        pages.update(pending)
                        pending.clear()
                    else:
                        shared = row
                    row["item"]["pages"] = count
                    row["pages"] = sorted(pages)
                    if not pages:
                        continue
                updated.append((owner, row))
            if pending and shared:
                # A change in classification must keep the account's old choices private.
                updated.append((scope, {**shared, "pages": sorted(pending)}))
            db.execute("UPDATE basket SET revision=?,payload=? WHERE singleton=1",
                       (revision + 1, json.dumps(updated, ensure_ascii=False)))
            db.execute("DELETE FROM basket_page_checks WHERE scope=? AND artwork=?", (scope, artwork))

    @contextmanager
    def pending_download_ids(self):
        """Hold a stable view of unconfirmed batch IDs across all accounts."""
        with self._lock:
            if not self.path.exists():
                yield []
                return
            with self._connection() as connection:
                # Queue edits wait until receipt pruning has committed.
                connection.execute("BEGIN IMMEDIATE")
                rows = connection.execute("""
                    SELECT json_extract(chunk.payload, '$.requestId')
                    FROM tasks AS task JOIN task_chunks AS chunk ON chunk.task_id = task.id
                    WHERE chunk.ordinal >= json_extract(task.payload, '$._cursor')
                    UNION
                    SELECT json_extract(chunk.value, '$.requestId')
                    FROM tasks AS task, json_each(task.payload, '$.remainingChunks') AS chunk
                    WHERE json_type(task.payload, '$._cursor') IS NULL
                """)
                yield [row[0] for row in rows]

    def apply_task_update(self, data: dict) -> dict:
        update_only = data.get("updateOnly", False)
        if type(update_only) is not bool:
            raise ValueError("invalid task update mode")
        if "checkpoint" in data:
            return self.advance_task(data["checkpoint"], data["scope"])
        return self.save_task(data.get("task"), data["scope"], require_existing=update_only,
                              expected=data.get("expectedTask"))

    def save_task(self, value: dict, scope: str, *, expected: dict | None = None,
                  require_existing: bool = False, migrating: bool = False,
                  confirmed_chunks: Sequence[dict] = ()) -> dict:
        task = normalize_task(value)
        previous = normalize_task(expected) if expected is not None else None
        task_id = task["id"]
        cursor = 0
        with self._write(scope) as connection:
            old = connection.execute("SELECT scope,payload FROM tasks WHERE id=?", (task_id,)).fetchone()
            if connection.execute("SELECT 1 FROM task_removals WHERE id=?", (task_id,)).fetchone():
                raise TaskConflictError("任务已移除，请重新发起下载")
            if old:
                if old[0] != scope:
                    raise ValueError("task belongs to another account")
                header = _task_header(task_id, old[1])
                if task.get("selectionKey"):
                    cursor = header.get("_cursor", 0)
                stored = self._expand_task(connection, header)
                # Exact replays after a lost reply are harmless, even when the
                # request still carries the previous revision.
                if stored["revision"] and {**task, "revision": stored["revision"]} == stored:
                    return stored
                if task["revision"] != stored["revision"] or (previous is not None and previous != stored):
                    raise TaskConflictError("任务进度已在另一个窗口更新，请重新读取任务")
                if migrating:
                    # Only server-side receipt reconciliation may re-plan an old queue.
                    if previous is None or stored.get("chunkPolicy") or not task.get("chunkPolicy"):
                        raise TaskConflictError("任务分批方式已更新，请重新读取任务")
                    if task.get("selectionKey") and len(confirmed_chunks) != task["completedBatches"] - stored["completedBatches"]:
                        raise ValueError("migration receipts do not match progress")
                else:
                    _check_task_edit(stored, task, adjusting=previous is not None)
            else:
                if require_existing or task["revision"] or previous is not None or migrating:
                    raise TaskConflictError("任务已移除，请重新读取任务")
                if task.get("selectionKey") and task["completedBatches"]:
                    raise ValueError("a new selection must include all batches")
                total, own = connection.execute(
                    "SELECT COUNT(*),COALESCE(SUM(scope=?),0) FROM tasks", (scope,),
                ).fetchone()
                if total >= TASK_LIMIT:
                    raise TaskCapacityError(own, total - own)
            task["revision"] += 1
            # Keep the already confirmed prefix on retries. A migration can
            # also discover completed batches while reconciling old receipts.
            connection.execute("DELETE FROM task_chunks WHERE task_id=? AND ordinal>=?", (task_id, cursor))
            confirmed = confirmed_chunks if migrating and task.get("selectionKey") else ()
            connection.executemany(
                "INSERT INTO task_chunks VALUES (?,?,?)",
                ((task_id, i, json.dumps(chunk, ensure_ascii=False))
                 for i, chunk in enumerate((*confirmed, *task["remainingChunks"]), start=cursor)),
            )
            compact = {k: v for k, v in task.items() if k != "remainingChunks"}
            compact["_cursor"] = cursor + len(confirmed)
            connection.execute("INSERT OR REPLACE INTO tasks VALUES (?,?,?)",
                               (task_id, scope, json.dumps(compact, ensure_ascii=False)))
        return task

    def _expand_task(self, connection, task, *, head=None):
        completed = []
        if "_cursor" in task:
            cursor = _integer(task.pop("_cursor"), 0, 1000)
            task.pop("_lastRequest", None)
            # Queue admission and prefetch still read just the requested head.
            start = 0 if head is None and task.get("selectionKey") else cursor
            rows = connection.execute(
                "SELECT ordinal,payload FROM task_chunks WHERE task_id=? AND ordinal>=? ORDER BY ordinal LIMIT ?",
                (task["id"], start, head if head is not None else -1),
            )
            remaining = []
            for ordinal, payload in rows:
                if ordinal < cursor:
                    completed.append(payload)
                    continue
                if ordinal != cursor + len(remaining):
                    raise TaskConflictError("下载分批记录缺失，请重新读取任务")
                chunk = json.loads(payload)
                remaining.append(_normalize_chunk(chunk) if head is not None else chunk)
            task["remainingChunks"] = remaining
            if head is not None:
                if not remaining:
                    raise TaskConflictError("下载分批记录缺失，请重新读取任务")
                return task
        selection_key = task.pop("selectionKey", None)
        task = normalize_task(task)
        if selection_key is not None:
            try:
                # Older edits could compact the confirmed prefix. Its count
                # cannot prove which pages the download actually handled.
                if len(completed) != task["completedBatches"]:
                    raise ValueError("missing completed chunk")
                self._verify_selection(selection_key, task, completed)
            except (ValueError, RecursionError) as error:
                # Lost evidence must not hide the remaining queue or clear the basket.
                logging.getLogger(__name__).warning("Ignoring inconsistent basket selection for task %s: %s",
                                                    task["id"], error)
            else:
                task["selectionKey"] = selection_key
        return task

    def _verify_selection(self, key, task, completed):
        if not completed:
            _check_selection(key, task)
            return
        # Another process may have edited the same revision. Reuse a successful
        # check only for identical inputs, never by task ID or cursor alone.
        inputs = [key, task["savedCount"], completed, [chunk["groups"] for chunk in task["remainingChunks"]]]
        digest = hashlib.sha256(json.dumps(inputs, ensure_ascii=False).encode("utf-8")).digest()
        if self._verified_selections.get(task["id"]) == digest:
            return
        history = [_normalize_chunk(json.loads(raw)) for raw in completed]
        _check_selection(key, task, history)
        if task["id"] not in self._verified_selections and len(self._verified_selections) >= TASK_LIMIT:
            del self._verified_selections[next(iter(self._verified_selections))]
        self._verified_selections[task["id"]] = digest

    def advance_task(self, value: dict, scope: str) -> dict:
        if not isinstance(value, dict) or set(value) != {"id", "revision", "requestId", "progress"}:
            raise ValueError("invalid checkpoint")
        task_id = _request_id(value["id"])
        request_id = _request_id(value["requestId"])
        revision = _integer(value["revision"], 0, 2147483647)
        progress = value["progress"]
        if not isinstance(progress, dict) or set(progress) != {"savedCount", "fileCount", "skippedCount", "firstSaved"}:
            raise ValueError("invalid checkpoint progress")
        for key, maximum in (("savedCount", 1000), ("fileCount", 2000), ("skippedCount", 1000)):
            _integer(progress[key], 0, maximum)
        if not isinstance(progress["firstSaved"], str) or len(progress["firstSaved"]) > 32768:
            raise ValueError("invalid checkpoint path")
        with self._write(scope) as connection:
            row = connection.execute("SELECT payload FROM tasks WHERE id=? AND scope=?", (task_id, scope)).fetchone()
            if not row:
                raise TaskConflictError("任务已移除，请重新读取")
            task = _task_header(task_id, row[0])
            if task.get("_lastRequest") == request_id and task["revision"] == revision + 1:
                if any(task[key] != value for key, value in progress.items()):
                    raise TaskConflictError("上次保存的下载进度与本次下载记录不符")
                return {"revision": task["revision"]}
            if task["revision"] != revision or "_cursor" not in task:
                raise TaskConflictError("任务已更新，请重新读取")
            chunk = connection.execute("SELECT payload FROM task_chunks WHERE task_id=? AND ordinal=?",
                                       (task_id, task["_cursor"])).fetchone()
            head = json.loads(chunk[0]) if chunk else None
            if not head or head["requestId"] != request_id:
                raise TaskConflictError("下载记录与当前任务不符")
            processed = progress["savedCount"] - task["savedCount"]
            skipped = progress["skippedCount"] - task["skippedCount"]
            files = progress["fileCount"] - task["fileCount"]
            saved = processed - skipped
            if (processed != head["pageCount"] or not 0 <= skipped <= processed
                    or not saved <= files <= saved * 2):
                raise ValueError("checkpoint does not match the completed chunk")
            task.update(progress)
            task["completedBatches"] += 1
            task["_cursor"] += 1
            task["revision"] += 1
            task["_lastRequest"] = request_id
            if task["completedBatches"] >= task["totalBatches"]:
                raise ValueError("completed task must be removed")
            connection.execute("UPDATE tasks SET payload=? WHERE id=?", (json.dumps(task, ensure_ascii=False), task_id))
            return {"revision": task["revision"]}

    def delete_task(self, task_id: str, scope: str, *, revision: int | None = None) -> bool:
        deleted, _ = self.remove_task(task_id, scope, revision=revision)
        return deleted

    def remove_task(self, task_id: str, scope: str, *, revision: int | None = None) -> tuple[bool, str | None]:
        """Read the cancellation target and remove this revision in one transaction."""
        _request_id(task_id)
        if revision is not None:
            _integer(revision, 0, 2147483647)
        with self._write(scope) as connection:
            row = connection.execute("SELECT payload FROM tasks WHERE id=? AND scope=?", (task_id, scope)).fetchone()
            if not row:
                return False, None
            header = _task_header(task_id, row[0])
            if revision is not None and header.get("revision", 0) != revision:
                raise TaskConflictError("任务已在另一个窗口更新，请重新读取后移除")
            try:
                task = self._expand_task(connection, header, head=1)
                request_id = task["remainingChunks"][0]["requestId"]
            except (ValueError, RecursionError) as error:
                # An incomplete head cannot identify an active request to cancel.
                # Never substitute the next batch for it.
                logging.getLogger(__name__).warning("Missing head for removed task %s: %s", task_id, error)
                request_id = None
            connection.execute("INSERT OR IGNORE INTO task_removals VALUES (?)", (task_id,))
            connection.execute("DELETE FROM task_chunks WHERE task_id=?", (task_id,))
            connection.execute("DELETE FROM tasks WHERE id=? AND scope=?", (task_id, scope))
            return True, request_id

    def has_task(self, task_id: str, scope: str) -> bool:
        _request_id(task_id)
        with self._lock:
            if not self.path.exists():
                return False
            with self._connection() as connection:
                return connection.execute("SELECT 1 FROM tasks WHERE id=? AND scope=?", (task_id, scope)).fetchone() is not None

    def get_task(self, task_id: str, scope: str, *, head: int | None = None) -> dict | None:
        _request_id(task_id)
        with self._lock:
            if not self.path.exists():
                return None
            with self._connection() as connection:
                connection.execute("BEGIN")
                row = connection.execute("SELECT payload FROM tasks WHERE id=? AND scope=?", (task_id, scope)).fetchone()
                if not row:
                    return None
                return self._expand_task(connection, _task_header(task_id, row[0]), head=head)
