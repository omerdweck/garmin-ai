"""
Refuses a request body larger than any the app has a use for.

FastAPI reads the whole body into memory before the route runs - before the
login check, too - so without this a single anonymous request of a few
hundred megabytes takes the process down. Field limits in the models don't
help: they are checked after the body was read.

Caddy has the same limit (caddy/Caddyfile). This one is here as well because
it doesn't depend on what stands in front of the app.
"""

from starlette.exceptions import HTTPException
from starlette.responses import JSONResponse

# The largest real bodies: a profile picture (200 KB, ~270 KB as base64) and
# a workout (40 KB).
MAX_BODY_BYTES = 512 * 1024
TOO_LARGE = "הבקשה גדולה מדי."


class BodyLimitMiddleware:
    def __init__(self, app, max_bytes: int = MAX_BODY_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.max_bytes:
            await JSONResponse({"detail": TOO_LARGE}, status_code=413)(scope, receive, send)
            return

        # Counted as well: a chunked body declares no length.
        received = 0

        async def counted():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    # FastAPI lets an HTTPException raised while it reads the
                    # body through as it is, so this becomes the response.
                    raise HTTPException(status_code=413, detail=TOO_LARGE)
            return message

        await self.app(scope, counted, send)
