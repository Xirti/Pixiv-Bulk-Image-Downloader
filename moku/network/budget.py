"""Per-user Pixiv admission, pacing and cooldown shared by MOKU editions."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import math
import os
from pathlib import Path
import sqlite3
import threading
import time
import uuid

from moku.pixiv_adapter import PixivPolicyError
from runtime_identity import process_identity, windows_boot


SLOT_WAIT_SECONDS = 15
SEND_WAIT_SECONDS = 30
ANIMATION_DOWNLOAD_SECONDS = 600
DOWNLOAD_SLOT_WAIT_SECONDS = ANIMATION_DOWNLOAD_SECONDS + SEND_WAIT_SECONDS
DOWNLOAD_SLOT_LIMITS = {"safe": 1, "normal": 3, "fast": 8}
MAX_DOWNLOAD_SLOTS = DOWNLOAD_SLOT_LIMITS["fast"]
# A safe download's longest rest (4.7 seconds) with maximum backoff is 18.8 s.
MAX_LOCAL_PACING_SECONDS = 20


class RequestDeferredError(PixivPolicyError):
    def __init__(self, kind: str, seconds: float):
        self.kind = kind
        self.retry_after = max(1, math.ceil(seconds))
        message = (f"向 Pixiv 发送的请求过于频繁，请在 {self.retry_after} 秒后继续"
                   if kind == "upstream_rate_limit" else "网络请求正在排队，请稍后继续")
        super().__init__(message)


class ReadPriority:
    """One shared reader may promote its request once, including while queued."""
    def __init__(self, background: int = 1):
        self._foreground = threading.Event()
        self.background = background

    def promote(self):
        self._foreground.set()

    @property
    def value(self) -> int:
        return 0 if self._foreground.is_set() else self.background


def priority_value(priority: int | ReadPriority) -> int:
    return priority.value if isinstance(priority, ReadPriority) else priority


def slot_deadline(lane: str, entered: float) -> float:
    # A healthy archive can occupy the last download slot for the full transfer.
    return entered + (DOWNLOAD_SLOT_WAIT_SECONDS if lane == "download" else SLOT_WAIT_SECONDS)


def retry_after_seconds(value: str | None, *, now: float | None = None) -> float | None:
    if not value:
        return None
    current = time.time() if now is None else now
    try:
        seconds = float(value) if value.isascii() and value.isdecimal() else parsedate_to_datetime(value).timestamp() - current
    except (ValueError, TypeError, OverflowError):
        return None
    return max(0.0, seconds) if math.isfinite(seconds) else None


class SharedRequestBudget:
    def __init__(self, path: Path | None = None):
        directory = os.environ.get("MOKU_SHARED_NETWORK_DIR")
        self.path = path or ((Path(directory) if directory else Path(os.environ["LOCALAPPDATA"]) / "MOKU-Shared") / "network.sqlite3")
        self._boot, self._before_boot = windows_boot()
        # Older releases treat the identifier as opaque after the boot prefix.
        # The suffix advertises support for the wider shared download lane.
        identifier = uuid.uuid4().hex + ":d8"
        self.owner = f"boot:{self._boot}:{identifier}" if self._boot is not None else identifier
        self.pid = os.getpid()
        self.created = process_identity(self.pid)
        self._mode = "safe"
        self._ready = False
        self._connection = None
        self._lock = threading.RLock()
        self._initialize_lock = threading.Lock()
        self._gc_at = 0.0
        self._released = set()

    def _initialize(self):
        with self._initialize_lock:
            if self._ready:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            connection = None
            try:
                connection = sqlite3.connect(self.path, timeout=5, isolation_level=None, check_same_thread=False)
                # Concurrent first opens can fail a journal-mode lock upgrade
                # immediately, even with SQLite's normal busy timeout.
                connection.execute("PRAGMA busy_timeout=50")
                deadline = time.monotonic() + 5
                while True:
                    try:
                        connection.execute("PRAGMA journal_mode=WAL")
                        break
                    except sqlite3.OperationalError as exc:
                        if exc.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} or time.monotonic() >= deadline:
                            raise
                        time.sleep(.025)
                connection.execute("PRAGMA busy_timeout=5000")
                connection.execute("PRAGMA synchronous=NORMAL")
                version = connection.execute("PRAGMA user_version").fetchone()[0]
                if version > 1:
                    raise PixivPolicyError("共享网络调度库来自较新版本，请更新 MOKU")
                connection.executescript("""
                    CREATE TABLE IF NOT EXISTS owners (
                        id TEXT PRIMARY KEY, pid INTEGER NOT NULL, created INTEGER NOT NULL,
                        mode TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS tickets (
                        id TEXT PRIMARY KEY, owner TEXT NOT NULL, kind TEXT NOT NULL,
                        lane TEXT NOT NULL, priority INTEGER NOT NULL, born REAL NOT NULL,
                        running INTEGER NOT NULL DEFAULT 0);
                    CREATE INDEX IF NOT EXISTS ticket_queue ON tickets(kind, lane, running);
                    CREATE TABLE IF NOT EXISTS lanes (
                        name TEXT PRIMARY KEY, credits REAL NOT NULL, updated REAL NOT NULL,
                        next_send REAL NOT NULL, burst_after REAL NOT NULL, refill REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS policy (
                        id INTEGER PRIMARY KEY CHECK(id=1), cooldown REAL NOT NULL, limits INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS cooldown_clock (
                        id INTEGER PRIMARY KEY CHECK(id=1), boot TEXT NOT NULL,
                        wall_deadline REAL NOT NULL, limits INTEGER NOT NULL, deadline REAL NOT NULL);
                    INSERT OR IGNORE INTO policy VALUES(1,0,0);
                    PRAGMA user_version=1;
                """)
                connection.commit()
                connection.execute("PRAGMA busy_timeout=50")
                self._connection = connection
                self._ready = True
            except sqlite3.Error as exc:
                raise PixivPolicyError("共享网络调度库初始化失败，请检查资料目录") from exc
            finally:
                if not self._ready and connection is not None:
                    connection.close()

    @contextmanager
    def _transaction(self, check=lambda: None):
        self._initialize()
        connection = self._connection
        deadline = time.monotonic() + 5
        while True:
            check()
            if time.monotonic() >= deadline:
                raise RequestDeferredError("request_queue", 1)
            if not self._lock.acquire(timeout=.05):
                continue
            try:
                dead = []
                now = time.monotonic()
                if now >= self._gc_at:
                    owners = connection.execute("SELECT id,pid,created FROM owners").fetchall()
                    # Native liveness queries run outside the write transaction.
                    for owner, pid, created in owners:
                        recorded_boot = owner.split(":", 2)[1] if owner.startswith("boot:") else None
                        if self._boot is not None and recorded_boot is not None and recorded_boot != self._boot:
                            dead.append(owner)
                            continue
                        identity = process_identity(pid)
                        if identity == -1:
                            # Legacy IDs cannot prove which boot created them.
                            # Retain ambiguous claims; old FILETIMEs prove PID reuse.
                            if (recorded_boot is None or self._boot is None) and 0 < created < self._before_boot:
                                dead.append(owner)
                        elif identity is None or identity != created:
                            dead.append(owner)
                    self._gc_at = now + .5
                connection.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as exc:
                self._lock.release()
                if exc.sqlite_errorcode not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED}:
                    raise PixivPolicyError("共享网络调度库读写失败，请检查资料目录") from exc
                time.sleep(.01)
            except BaseException:
                self._lock.release()
                raise
        try:
            for owner in dead:
                connection.execute("DELETE FROM tickets WHERE owner=?", (owner,))
                connection.execute("DELETE FROM owners WHERE id=?", (owner,))
            if connection.execute("SELECT COUNT(*) FROM owners").fetchone()[0] == 0:
                connection.execute("DELETE FROM lanes")
            connection.execute("INSERT OR IGNORE INTO owners VALUES(?,?,?,?)", (self.owner, self.pid, self.created, self._mode))
            released = tuple(self._released)
            for token in released:
                connection.execute("DELETE FROM tickets WHERE id=?", (token,))
            yield connection
            connection.commit()
            self._released.difference_update(released)
        except sqlite3.Error as exc:
            connection.rollback()
            raise PixivPolicyError("共享网络调度库读写失败，请检查资料目录") from exc
        except BaseException:
            connection.rollback()
            raise
        finally:
            self._lock.release()

    def set_mode(self, mode: str):
        with self._lock:
            with self._transaction() as connection:
                connection.execute("UPDATE owners SET mode=? WHERE id=?", (mode, self.owner))
            self._mode = mode

    def _cooldown(self, connection):
        wall_deadline, limits, boot_deadline = connection.execute("""
            SELECT p.cooldown, p.limits, c.deadline
            FROM policy AS p LEFT JOIN cooldown_clock AS c
                ON p.id=c.id AND c.boot=? AND c.wall_deadline=p.cooldown AND c.limits=p.limits
            WHERE p.id=1
        """, (self._boot,)).fetchone()
        # A reboot or a write by an older edition falls back to the wall clock.
        if boot_deadline is None:
            return max(0.0, wall_deadline - time.time()), limits, False
        return max(0.0, boot_deadline - time.monotonic()), limits, True

    def _save_cooldown(self, connection, seconds, limits):
        wall_deadline = time.time() + seconds
        connection.execute("UPDATE policy SET cooldown=?,limits=? WHERE id=1", (wall_deadline, limits))
        if self._boot is not None:
            connection.execute("INSERT OR REPLACE INTO cooldown_clock VALUES(1,?,?,?,?)",
                               (self._boot, wall_deadline, limits, time.monotonic() + seconds))

    def snapshot(self) -> dict:
        with self._transaction() as connection:
            cooldown, limits, _ = self._cooldown(connection)
            active, queued = connection.execute("SELECT COALESCE(SUM(running),0),COUNT(*)-COALESCE(SUM(running),0) FROM tickets WHERE kind='slot'").fetchone()
        return {"cooldownSeconds": math.ceil(cooldown), "active": active, "queued": queued, "rateLimits": limits}

    def restore_cooldown(self, seconds: float) -> float:
        with self._transaction() as connection:
            remaining, limits, current_boot = self._cooldown(connection)
            # Treat the settings file as an older copy once SQLite owns the
            # cooldown for this boot, even if that cooldown has already elapsed.
            if not current_boot:
                remaining = max(remaining, seconds)
                if remaining:
                    self._save_cooldown(connection, remaining, limits)
            return remaining

    def limit(self, seconds: float | None) -> RequestDeferredError:
        with self._transaction() as connection:
            remaining, limits, _ = self._cooldown(connection)
            delay = seconds if seconds is not None else min(600, 60 * 2 ** min(limits, 4))
            remaining = max(remaining, delay, 1)
            self._save_cooldown(connection, remaining, limits + 1)
            deadline = time.monotonic() + remaining
            connection.execute("UPDATE lanes SET credits=0,updated=?,next_send=MAX(next_send,?),burst_after=MAX(burst_after,?)",
                               (deadline, deadline, deadline))
        return RequestDeferredError("upstream_rate_limit", remaining)

    @contextmanager
    def _ticket(self, kind, lane, priority, check):
        token = uuid.uuid4().hex
        with self._transaction(check) as connection:
            count = connection.execute("SELECT COUNT(*) FROM tickets WHERE kind=? AND lane=? AND running=0", (kind, lane)).fetchone()[0]
            if count >= 64:
                raise RequestDeferredError("request_queue", 2)
            connection.execute("INSERT INTO tickets(id,owner,kind,lane,priority,born) VALUES(?,?,?,?,?,?)", (token,self.owner,kind,lane,priority,time.monotonic()))
        try:
            yield token
        finally:
            # Retain cleanup intent if a temporary database failure prevents
            # release. The next successful transaction completes the deletion.
            with self._lock:
                self._released.add(token)
            with self._transaction():
                pass

    def _turn(self, connection, token, kind, lane):
        cooldown, _, _ = self._cooldown(connection)
        if cooldown > 0:
            raise RequestDeferredError("upstream_rate_limit", cooldown)
        safe = connection.execute("SELECT 1 FROM owners JOIN tickets ON owners.id=tickets.owner WHERE owners.mode='safe' LIMIT 1").fetchone() is not None
        first = connection.execute("SELECT id FROM tickets WHERE kind=? AND lane=? AND running=0 ORDER BY MAX(0,priority-(?-born)/5),born,id LIMIT 1", (kind,lane,time.monotonic())).fetchone()
        return first is not None and first[0] == token, safe

    @contextmanager
    def slot(self, lane: str, check, *, priority: int | ReadPriority = 0,
             maximum: int | Callable[[], int] = 2, deadline: float | None = None):
        if deadline is None:
            deadline = slot_deadline(lane, time.monotonic())
        queued_priority = priority_value(priority)
        with self._ticket("slot", lane, queued_priority, check) as token:
            while True:
                check()
                if time.monotonic() >= deadline:
                    raise RequestDeferredError("request_queue", 2)
                # The coordinator can publish its mode while holding its lock
                # and opening a database transaction. Read its state first.
                current_maximum = maximum() if callable(maximum) else maximum
                with self._transaction(check) as connection:
                    value = priority_value(priority)
                    if value != queued_priority:
                        connection.execute("UPDATE tickets SET priority=? WHERE id=?", (value, token))
                        queued_priority = value
                    first, safe = self._turn(connection, token, "slot", lane)
                    active = connection.execute("SELECT COUNT(*) FROM tickets WHERE kind='slot' AND lane=? AND running=1", (lane,)).fetchone()[0]
                    shared_maximum = 1 if safe else 2
                    if lane == "download" and not safe:
                        ordinary, legacy = connection.execute("""
                            SELECT MAX(owners.mode!='fast'), MAX(owners.id NOT GLOB '*:d8')
                            FROM tickets JOIN owners ON tickets.owner=owners.id
                            WHERE tickets.kind='slot' AND tickets.lane='download'
                        """).fetchone()
                        if legacy:
                            shared_maximum = 2 if ordinary else 4
                        else:
                            shared_maximum = DOWNLOAD_SLOT_LIMITS["normal"] if ordinary else MAX_DOWNLOAD_SLOTS
                    admitted = first and active < min(current_maximum, shared_maximum)
                    if admitted:
                        connection.execute("UPDATE tickets SET running=1 WHERE id=?", (token,))
                if admitted:
                    break
                time.sleep(.05)
            yield

    def before_send(self, image_only: bool, check, *, priority=0, delay=.275, backoff=0, pacing=None):
        lane = "image" if image_only else "api"
        deadline = time.monotonic() + SEND_WAIT_SECONDS
        queued_priority = priority_value(priority)
        with self._ticket("send", lane, queued_priority, check) as token:
            while True:
                check()
                if time.monotonic() >= deadline:
                    raise RequestDeferredError("request_queue", 2)
                current_delay, current_backoff = pacing() if pacing else (delay, backoff)
                with self._transaction(check) as connection:
                    value = priority_value(priority)
                    if value != queued_priority:
                        connection.execute("UPDATE tickets SET priority=? WHERE id=?", (value, token))
                        queued_priority = value
                    first, safe = self._turn(connection, token, "send", lane)
                    if safe and value >= 2:
                        raise RequestDeferredError("background_paused", 1)
                    now = time.monotonic()
                    interval = max(current_delay, (1.5 if lane == "api" else .35) if safe else 0) * (2 ** current_backoff)
                    capacity = 1 if safe or current_backoff else 4 if image_only else 2
                    connection.execute("INSERT OR IGNORE INTO lanes VALUES(?,1,?,0,0,?)", (lane,now,interval))
                    credits, updated, next_send, burst_after, refill = connection.execute("SELECT credits,updated,next_send,burst_after,refill FROM lanes WHERE name=?", (lane,)).fetchone()
                    # _turn has already enforced Pixiv's persisted wall-clock cooldown.
                    # Waiting clients can replace refill without changing the
                    # last sender's deadline, so use the full local pacing range.
                    maximum_debt = max(MAX_LOCAL_PACING_SECONDS, interval, refill)
                    valid_refill = math.isfinite(refill) and refill > 0
                    if not valid_refill or updated > now or max(next_send, burst_after) > now + maximum_debt:
                        credits, updated, refill = 0, now, interval
                        next_send = burst_after = now + interval
                    credits = min(capacity, credits + max(0,now-updated)/max(interval,refill))
                    burst = not safe and not current_backoff and value == 0
                    admitted = first and credits >= 1 and now >= (burst_after if burst else next_send)
                    if admitted:
                        credits -= 1
                        next_send = now + interval
                        burst_after = now + (.025 if image_only else .04)
                        refill = interval
                    connection.execute("UPDATE lanes SET credits=?,updated=?,next_send=?,burst_after=?,refill=? WHERE name=?",
                                       (credits, now, next_send, burst_after, refill, lane))
                if admitted:
                    return
                time.sleep(.05)
