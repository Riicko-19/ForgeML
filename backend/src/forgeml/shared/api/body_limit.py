"""Refuse request bodies that are larger than any valid request needs."""

from __future__ import annotations

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from forgeml.shared.api.error_handlers import request_too_large_response

MAX_BODY_BYTES = 10 * 1024 * 1024
#: Multipart headers around an uploaded file, on top of the archive itself.
_MULTIPART_OVERHEAD_BYTES = 1024 * 1024


class BodyLimitMiddleware:
    """Bound every request body; package uploads get their own larger limit.

    A declared Content-Length is refused before anything is read. A body sent
    without one is counted as it arrives.
    """

    def __init__(self, app: ASGIApp, upload_path: str, max_archive_bytes: int) -> None:
        self._app = app
        self._upload_path = upload_path
        self._max_upload_bytes = max_archive_bytes + _MULTIPART_OVERHEAD_BYTES

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        is_upload = scope.get("path") == self._upload_path
        limit = self._max_upload_bytes if is_upload else MAX_BODY_BYTES
        declared = dict(scope.get("headers", [])).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > limit:
            await request_too_large_response()(scope, receive, send)
            return

        received = 0

        async def bounded_receive() -> Message:
            nonlocal received
            message = await receive()
            received += len(message.get("body", b""))
            if received > limit:
                raise HTTPException(status_code=413)
            return message

        await self._app(scope, bounded_receive, send)
