"""Bound JSON input before decoding, including bodies sent without Content-Length."""

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send


class BodyLimit:
    def __init__(self, app: ASGIApp, limit: int = 1024 * 1024):
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        for key, value in scope["headers"]:
            if key == b"content-length" and (
                len(value) > 12 or not value.isdigit() or int(value) > self.limit
            ):
                return await JSONResponse(
                    {"detail": "BODY_TOO_LARGE"}, status_code=413
                )(scope, receive, send)

        nbytes = 0

        async def bounded():
            nonlocal nbytes
            message = await receive()
            nbytes += len(message.get("body", b""))
            if nbytes > self.limit:
                raise HTTPException(413, "BODY_TOO_LARGE")
            return message

        return await self.app(scope, bounded, send)
