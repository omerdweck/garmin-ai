"""
More requests at the same moment than there are database connections. Each
borrows one, moves to another thread and needs it still: without a place in
line they all waited for each other, and the site stood still for 30 seconds.
"""

import asyncio
import time

import httpx
from fastapi import Depends, FastAPI, Request
from sqlmodel import Session, text

from app.db import session as db
from app.db.session import get_session, release_place


def _who(session: Session = Depends(get_session)) -> int:
    return session.exec(text("SELECT 1")).one()[0]


def _app() -> FastAPI:
    app = FastAPI()

    @app.get("/page")
    def page(who: int = Depends(_who), session: Session = Depends(get_session)) -> int:
        session.exec(text("SELECT pg_sleep(0.02)"))
        return who

    @app.get("/slow")
    def slow(request: Request, who: int = Depends(_who), session: Session = Depends(get_session)) -> int:
        session.close()
        release_place(request)
        time.sleep(2)  # Garmin, taking its time
        return who

    return app


def _get(paths: list[str]) -> tuple[list[int], dict[str, float]]:
    async def run():
        db._places = asyncio.Semaphore(db.AT_ONCE)  # one belongs to one event loop
        started, last = time.monotonic(), {}
        transport = httpx.ASGITransport(app=_app())
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            async def one(path):
                status = (await client.get(path)).status_code
                last[path] = time.monotonic() - started
                return status

            codes = await asyncio.gather(*(one(p) for p in paths))
        assert db._places._value == db.AT_ONCE  # every place was given back, once
        return codes, last

    return asyncio.run(run())


def test_two_hundred_requests_at_once_are_all_answered():
    codes, last = _get(["/page"] * 200)
    assert codes == [200] * 200
    assert last["/page"] < 15


def test_slow_garmin_logins_do_not_take_the_places():
    codes, last = _get(["/slow"] * db.AT_ONCE + ["/page"] * 20)
    assert set(codes) == {200}
    assert last["/page"] < 1.5 < last["/slow"]
