# SPDX-License-Identifier: GPL-3.0-only
# MOKU — Xirti / Aperia
# Source: https://github.com/Xirti/Pixiv-Bulk-Image-Downloader
"""Keep each download bound to its original account, queue and cancellation event."""
from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from moku.downloads.admission import DownloadAdmission
from moku.downloads.requests import DownloadRequests, queued_download_result
from moku.gallery.requests import SearchCancelledError
from moku.downloads.workspace import TaskConflictError, WorkspaceStore, queued_download_request


@dataclass(frozen=True)
class DownloadIdentity:
    owner: str
    generation: int
    authorized: bool
    epoch: int | None


@dataclass(frozen=True)
class DownloadSession:
    identity: DownloadIdentity
    queue_id: str | None
    request_id: str | None
    cancel: Event | None
    workspace: WorkspaceStore
    authorization: Callable[[DownloadIdentity], AbstractContextManager]

    def validate_request(self, path: str, data: dict) -> int | None:
        """Called under the account lock before replay and again on admission."""
        if self.queue_id is None:
            return None
        task = self.workspace.get_task(self.queue_id, self.identity.owner, head=1)
        if task:
            chunk = task["remainingChunks"][0]
            if queued_download_request(task, chunk, self.identity.owner) == (path, data):
                return chunk["pageCount"]
        raise TaskConflictError("任务进度或参数已更新，请重新读取任务")

    def check_head(self, *, depth: int = 1) -> dict | None:
        """The foreground batch must still be first, including at publication."""
        with self.authorization(self.identity):
            if self.queue_id is None:
                return None
            task = self.workspace.get_task(self.queue_id, self.identity.owner, head=depth)
            if not task or task["remainingChunks"][0]["requestId"] != self.request_id:
                raise SearchCancelledError("下载任务已移除或更新")
            return task

    def check_upcoming(self, chunk: dict) -> None:
        """A prepared chunk may have advanced to the head while it was read."""
        with self.authorization(self.identity):
            task = self.workspace.get_task(self.queue_id, self.identity.owner, head=3)
            if not task or chunk not in task["remainingChunks"][:3]:
                raise SearchCancelledError("预取任务已移除或更新")


def run_download(
    path: str, data: dict, *, cancel: Event | None, authorization: Callable, workspace: WorkspaceStore,
    requests: DownloadRequests, admission: DownloadAdmission, output_root: Path,
    execute: Callable[[DownloadSession], tuple[dict, int]],
) -> tuple[dict, int]:
    """Bind the account and verify the queue before looking up even a cached success."""
    with authorization() as identity:
        if data.get("queueId") is not None and data.get("scope") != identity.owner:
            return {"error": "这项任务不属于当前账户，请重新确认下载"}, 403
        session = DownloadSession(
            identity, data.get("queueId"), data.get("requestId"), cancel, workspace, authorization,
        )
        queued_pages = session.validate_request(path, data)

    registration = {
        "scope": str(identity.epoch) if identity.authorized else "public",
        "durable_scope": identity.owner,
        "output_root": output_root,
    }
    if cancel is None:
        # A receipt probe never owns a download job or an admission slot.
        payload, status = requests.probe(session.request_id, path, data, **registration)
        if status == 204:
            return {"inactive": True}, 200
    else:
        def validate():
            if session.queue_id is not None:
                with authorization(identity):
                    session.validate_request(path, data)

        def admitted():
            return admission.run(lambda: execute(session), cancel, validate=validate)

        payload, status = requests.run(
            session.request_id, path, data, admitted, cancel_event=cancel, **registration,
        )
    if status == 200 and queued_pages is not None:
        payload = queued_download_result(payload, queued_pages)
    return payload, status
