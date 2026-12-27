"""
The engine is a single object that manages a "pool" of connections to
Postgres - we don't open a new connection on every request, we borrow
a free one from the pool and return it when done. This is the standard
pattern for working with a DB in any serious framework.
"""

import asyncio

from anyio import from_thread
from fastapi import Depends, HTTPException, Request
from sqlalchemy import text
from sqlmodel import Session, create_engine

from app.core.config import settings

# Every connection reads and writes timestamps in UTC, whatever the server's
# own setting. The bookkeeping columns are `timestamp without time zone` and
# the code reads naive values back as UTC - which silently breaks on any
# Postgres whose default zone is not UTC (one installed on a laptop in Israel
# returns them three hours off). Pinning it here makes that impossible
# rather than relying on the postgres:16 image happening to default to UTC.
# See app/core/clock.py for the full convention.
engine = create_engine(
    settings.database_url,
    echo=False,
    pool_size=15,
    max_overflow=5,
    connect_args={"options": "-c timezone=UTC"},
)


# Requests that may hold a connection at once, in one process; the rest wait
# before taking anything. A request keeps its connection from the login check
# to the answer and changes threads on the way, so with more requests than
# connections + threads (15 + 40), those with a connection waited for a thread
# and every thread waited for a connection: nobody moved for 30 seconds.
# Never more than the pool has.
AT_ONCE = 15
WAIT_SECONDS = 30
_places = asyncio.Semaphore(AT_ONCE)


async def _place(request: Request):
    try:
        await asyncio.wait_for(_places.acquire(), WAIT_SECONDS)
    except asyncio.TimeoutError:
        raise HTTPException(status_code=503, detail="האתר עמוס כרגע. נסה שוב בעוד רגע.", headers={"Retry-After": "5"})
    given_back = False

    def give_back() -> None:
        nonlocal given_back
        if not given_back:
            given_back = True
            _places.release()

    request.state.give_back_place = give_back
    try:
        yield
    finally:
        give_back()


def release_place(request: Request) -> None:
    """
    For a route (a plain def) about to wait long for somebody else, after
    closing its session: others may use the database meanwhile. What it
    reads afterwards comes from the pool's few spare connections.
    """
    give_back = getattr(request.state, "give_back_place", None)
    if give_back is not None:  # None where a test supplies its own session
        from_thread.run_sync(give_back)


def get_session(_place: None = Depends(_place)):
    """
    FastAPI dependency: any endpoint that needs DB access requests this as
    a parameter, and FastAPI takes care of opening the session, handing it
    over, and closing it automatically afterwards.
    """
    with Session(engine) as session:
        yield session


def check_db_connection() -> bool:
    """Health check - used by /health to confirm the DB is actually reachable."""
    try:
        with Session(engine) as session:
            session.exec(text("SELECT 1"))
        return True
    except Exception:
        return False
