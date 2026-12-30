from __future__ import annotations

import copy
from contextvars import copy_context
import json
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, field

from moku.network.coordinator import REQUEST_PRIORITY
from moku.network.budget import ReadPriority
from moku.accounts.client import ACCOUNT_REQUEST_CHECK, ACCOUNT_SHARED_CHECK


class PreviewCancelledError(RuntimeError):
    pass


class PreviewBusyError(RuntimeError):
    pass


class _ConsumerCancellation(threading.Event):
    def __init__(self, lock):
        super().__init__()
        self.consumers: dict[object, threading.Event | None] = {}
        self._consumers_lock = lock

    def is_set(self):
        with self._consumers_lock:
            if self.consumers and all(event is not None and event.is_set() for event in self.consumers.values()):
                self.set()
            return super().is_set()


@dataclass
class _Load:
    generation: int
    stop: _ConsumerCancellation
    priority: ReadPriority | None = None
    done: threading.Event = field(default_factory=threading.Event)
    value: object = None
    error: Exception | None = None


class PreviewResources:
    """Bounded, account-scoped reuse of animation manifests and small ZIPs.

    Concurrent consumers share a load. Cancelling one consumer cannot cancel
    another; the upstream operation stops only when no consumer remains.
    Network work never runs under the cache lock. Workers are bounded and
    daemonized, so cancelled preview work cannot hold application exit open.
    """

    def __init__(self, *, max_bytes: int = 16 * 1024 * 1024, max_loads: int = 4, max_workers: int = 2) -> None:
        self._max_bytes = max_bytes
        self._max_loads = max_loads
        self._bytes = 0
        self._generation = 0
        self._cache: OrderedDict[tuple, tuple[float, object, int]] = OrderedDict()
        self._loads: dict[tuple, _Load] = {}
        self._lock = threading.RLock()
        self._slots = threading.BoundedSemaphore(max_workers)

    @staticmethod
    def _check_cancel(event: threading.Event | None) -> None:
        if event is not None and event.is_set():
            raise PreviewCancelledError("动图预览已取消")

    def _copy_result(self, value, generation, cancel_event):
        result = value if isinstance(value, bytes) else copy.deepcopy(value)
        self._check_cancel(cancel_event)
        with self._lock:
            if generation != self._generation:
                raise PreviewCancelledError("动图预览缓存已清理")
        return result

    def get(self, key: tuple, load: Callable[[threading.Event], object], *,
            ttl: float, cancel_event: threading.Event | None = None, priority: int | None = None):
        consumer = object()
        while True:
            self._check_cancel(cancel_event)
            with self._lock:
                now = time.monotonic()
                for old_key, (expires, _value, size) in list(self._cache.items()):
                    if expires <= now:
                        del self._cache[old_key]
                        self._bytes -= size
                cached = self._cache.get(key)
                if cached is not None:
                    self._cache.move_to_end(key)
                    generation = self._generation
                else:
                    job = self._loads.get(key)
                    if job is None:
                        if len(self._loads) >= self._max_loads:
                            raise PreviewBusyError("动图预览繁忙，请稍后再试")
                        job = _Load(self._generation, _ConsumerCancellation(self._lock),
                                    ReadPriority(priority) if priority is not None else None)
                        self._loads[key] = job
                        try:
                            context = copy_context()
                            shared_check = ACCOUNT_SHARED_CHECK.get()
                            if shared_check is not None:
                                context.run(ACCOUNT_REQUEST_CHECK.set,
                                    lambda check=shared_check, stop=job.stop: check(stop))
                            if job.priority is not None:
                                context.run(REQUEST_PRIORITY.set, job.priority)
                            threading.Thread(target=context.run, args=(self._run, key, job, load, ttl),
                                             name="moku-preview", daemon=True).start()
                        except Exception:
                            del self._loads[key]
                            raise
                    if not job.stop.is_set():
                        job.stop.consumers[consumer] = cancel_event
                        if priority == 0 and job.priority is not None:
                            job.priority.promote()
                        break
            if cached is not None:
                return self._copy_result(cached[1], generation, cancel_event)
            # A fully cancelled load cannot be reused or replaced while its
            # socket is still closing; wait without consuming another worker.
            job.done.wait(.05)
        try:
            while not job.done.wait(.05):
                self._check_cancel(cancel_event)
            self._check_cancel(cancel_event)
            if job.error is not None:
                raise job.error
            self._check_cancel(job.stop)
            return self._copy_result(job.value, job.generation, cancel_event)
        finally:
            with self._lock:
                del job.stop.consumers[consumer]
                if not job.stop.consumers and not job.done.is_set():
                    job.stop.set()

    def _run(self, key, job, load, ttl):
        acquired = False
        try:
            while not self._slots.acquire(timeout=.05):
                self._check_cancel(job.stop)
            acquired = True
            self._check_cancel(job.stop)
            job.value = load(job.stop)
            self._check_cancel(job.stop)
            if ttl <= 0:
                return
            size = (len(job.value) if isinstance(job.value, bytes) else
                    len(json.dumps(job.value, ensure_ascii=False).encode("utf-8")) * 6)
            with self._lock:
                if job.generation == self._generation and not job.stop.is_set() and size <= self._max_bytes:
                    while self._cache and (len(self._cache) >= 64 or self._bytes + size > self._max_bytes):
                        _old_key, (_expires, _value, old_size) = self._cache.popitem(last=False)
                        self._bytes -= old_size
                    self._cache[key] = (time.monotonic() + ttl, job.value, size)
                    self._bytes += size
        except Exception as exc:
            job.error = exc
        finally:
            if acquired:
                self._slots.release()
            with self._lock:
                if self._loads.get(key) is job:
                    del self._loads[key]
                job.done.set()

    def discard(self, key, expected) -> None:
        with self._lock:
            entry = self._cache.get(key)
            if entry is not None and entry[1] == expected:
                del self._cache[key]
                self._bytes -= entry[2]

    def clear(self) -> None:
        with self._lock:
            self._generation += 1
            self._cache.clear()
            self._bytes = 0
            for job in self._loads.values():
                job.stop.set()
