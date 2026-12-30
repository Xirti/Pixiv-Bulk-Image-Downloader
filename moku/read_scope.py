"""One read owns registration, contextual checks and final publication permission."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
import threading

from moku.accounts.pages import ACCOUNT_CACHE_ONLY
from moku.accounts.client import ACCOUNT_REQUEST_CHECK, ACCOUNT_SHARED_CHECK, AccountError
from moku.network.coordinator import REQUEST_PRIORITY, TrackedReadEvent


@contextmanager
def read_priority(priority: int, event: threading.Event | None):
    if priority > 0 and isinstance(event, TrackedReadEvent):
        event.priority.background = priority
        priority = event.priority
    token = REQUEST_PRIORITY.set(priority)
    try:
        yield
    finally:
        REQUEST_PRIORITY.reset(token)


@dataclass(frozen=True)
class SearchReadPolicy:
    """A warm request may run in safe mode. Speculative next pages may not."""
    warm: bool
    prefetch: bool

    @property
    def priority(self) -> int:
        return 2 if self.warm or self.prefetch else 0

    def skip(self, snapshot: Callable, downloading: Callable[[], bool]) -> bool:
        if not self.priority:
            return False
        state = snapshot()
        return bool(state["cooldownSeconds"]) or downloading() or (self.prefetch and state["mode"] == "safe")


@dataclass(frozen=True)
class ReadLease:
    authorized: bool
    authorization_epoch: int | None
    generation: int
    cancel_event: threading.Event | None
    _check_current: Callable[[threading.Event | None, int, int | None], None] = field(repr=False)

    def check(self) -> int | None:
        """Return only the account epoch validated by this check, never an anonymous one."""
        self._check_current(self.cancel_event, self.generation, self.authorization_epoch)
        return self.authorization_epoch


class ReadScopes:
    def __init__(self, *, track, capture_identity, check_current):
        self._track = track
        self._capture_identity = capture_identity
        self._check_current = check_current

    @contextmanager
    def request(self, request_id: str, *, capture_identity=None, require_account=False,
                priority: int | None = None, cache_only: bool | None = None):
        with self._track(request_id) as cancel_event:
            capture = self._capture_identity if capture_identity is None else capture_identity
            authorized, epoch, generation = capture()
            if require_account and not authorized:
                raise AccountError("reauth", "请先在「我的账号」完成所选方式的登录")
            lease = ReadLease(authorized, epoch, generation, cancel_event, self._check_current)
            with ExitStack() as bindings:
                token = ACCOUNT_REQUEST_CHECK.set(lease.check)
                bindings.callback(ACCOUNT_REQUEST_CHECK.reset, token)
                shared = lambda event: self._check_current(event, generation, epoch)
                token = ACCOUNT_SHARED_CHECK.set(shared)
                bindings.callback(ACCOUNT_SHARED_CHECK.reset, token)
                if priority is not None:
                    bindings.enter_context(read_priority(priority, cancel_event))
                if cache_only is not None:
                    token = ACCOUNT_CACHE_ONLY.set(cache_only)
                    bindings.callback(ACCOUNT_CACHE_ONLY.reset, token)
                lease.check()
                yield lease
