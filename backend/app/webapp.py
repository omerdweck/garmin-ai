"""
The Mini App's server process - separate from app/main.py on purpose.

app/main.py serves the paused website (/auth/login, /auth/register,
/garmin/link) and is bound to 127.0.0.1 on the server. This app is the one
Caddy exposes to the internet, so it contains the Mini App routes and
nothing else: a route that isn't registered here cannot be reached from
outside, whatever happens to the Caddyfile.

It also runs as a different database role (see docker-compose.prod.yml and
the miniapp_readonly migration) that can only read, and cannot read Garmin
tokens, passwords or coach conversations at all.
"""

from fastapi import Depends, FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import models  # noqa: F401 - registers every table, so foreign keys resolve
from app.core.body_limit import BodyLimitMiddleware
from app.core.clean_input import require_clean_input
from app.routers import admin, avatar, chat, feedback, miniapp, push, web_auth, web_garmin, widget
from app.routers import settings as settings_router
from app.routers import planner as planner_router

# docs_url/redoc_url/openapi_url off: an interactive map of every endpoint
# is useful on a laptop and a gift to anyone probing the public site.
app = FastAPI(
    title="Garmin AI - Mini App", docs_url=None, redoc_url=None, openapi_url=None,
    dependencies=[Depends(require_clean_input)],
)
app.add_middleware(BodyLimitMiddleware)
app.include_router(miniapp.router)
app.include_router(web_auth.router)
app.include_router(push.router)
app.include_router(avatar.router)
app.include_router(chat.router)
app.include_router(web_garmin.router)
app.include_router(settings_router.router)
app.include_router(planner_router.router)
app.include_router(admin.router)
app.include_router(feedback.router)
app.include_router(widget.router)


@app.exception_handler(RequestValidationError)
async def refuse_without_quoting(request: Request, exc: RequestValidationError) -> JSONResponse:
    """
    FastAPI's own 422, minus the refused value: on a login form that is the
    password, and half a surrogate pair quoted back can't be written at all.
    """
    errors = [{k: v for k, v in e.items() if k in ("type", "loc", "msg")} for e in exc.errors()]
    return JSONResponse({"detail": jsonable_encoder(errors)}, status_code=422)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok"}
