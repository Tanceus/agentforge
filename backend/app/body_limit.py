from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.config import get_settings


class BodySizeLimitMiddleware:
    """Reject large request bodies, including chunked ones that do not declare a length."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = get_settings().max_request_bytes
        length = Headers(scope=scope).get("content-length", "")
        if length.isdigit():
            # The server never delivers more than the declared length.
            if int(length) > limit:
                await self._reject(scope, receive, send)
            else:
                await self.app(scope, receive, send)
            return

        # No declared length: read at most ``limit`` bytes here, then replay them to the app.
        messages: list[Message] = []
        size = 0
        more = True
        while more:
            message = await receive()
            messages.append(message)
            size += len(message.get("body", b""))
            if size > limit:
                await self._reject(scope, receive, send)
                return
            more = message["type"] == "http.request" and message.get("more_body", False)

        async def replay() -> Message:
            return messages.pop(0) if messages else await receive()

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(scope: Scope, receive: Receive, send: Send) -> None:
        error = {"code": "payload_too_large", "message": "Request body is too large", "details": None}
        await JSONResponse(status_code=413, content={"error": error})(scope, receive, send)
