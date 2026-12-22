"""Reject oversized uploads before the multipart parser spools them to disk.

FastAPI parses a multipart body before it solves dependencies, so without this an anonymous
client could push any amount of data to a temp file before getting its 401. The limit is
`settings.max_upload_mb`, read per request.
"""

import json

from fastapi import UploadFile
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from supermarket.core.error_handlers import error_body
from supermarket.core.errors import PayloadTooLarge

READ_BLOCK = 1024 * 1024


def read_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read the upload block by block, stopping as soon as it is over the limit."""
    data = bytearray()
    while block := file.file.read(READ_BLOCK):
        data += block
        if len(data) > max_bytes:
            raise PayloadTooLarge(
                f"The file is larger than {max_bytes // (1024 * 1024)} MB",
                details={"max_bytes": max_bytes},
            )
    return bytes(data)


class UploadLimitMiddleware:
    def __init__(self, app: ASGIApp, *, path: str) -> None:
        self.app = app
        self.path = path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST" or scope["path"] != self.path:
            await self.app(scope, receive, send)
            return
        limit = scope["app"].state.settings.max_upload_mb * 1024 * 1024
        for name, value in scope["headers"]:
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    break  # let the framework reject it
                if declared > limit:
                    await self._reject(send, limit)
                    return
        seen = 0
        exceeded = False
        responded = False

        async def counting_receive() -> Message:
            nonlocal seen, exceeded
            if exceeded:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    exceeded = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal responded
            if not exceeded:
                await send(message)
            elif not responded:
                responded = True
                await self._reject(send, limit)

        await self.app(scope, counting_receive, guarded_send)

    @staticmethod
    async def _reject(send: Send, limit: int) -> None:
        body = json.dumps(
            error_body(
                "file_too_large",
                f"The file is larger than {limit // (1024 * 1024)} MB",
                {"max_bytes": limit},
            )
        ).encode()
        await send(
            {
                "type": "http.response.start",
                "status": 413,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                    (b"connection", b"close"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})
