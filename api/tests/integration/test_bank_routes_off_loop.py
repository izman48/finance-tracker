"""The bank routes leave the event loop free (10WH).

They are `async def` but their database work and decryption block, so on the
event loop one person's sync stopped every other request on the worker, and
enough syncs at once used up the connection pool with nobody left to give a
connection back. `core/off_loop.py` runs them on a few threads of their own.
"""
import asyncio
import threading
import uuid
from contextlib import contextmanager
from typing import Annotated

import anyio
import httpx
import pytest
from fastapi import Depends, FastAPI, HTTPException
from fastapi.routing import APIRoute
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.core import off_loop
from app.core.security import create_access_token, create_oauth_state, get_password_hash, set_session_dek
from app.core.user_crypto import current_dek, generate_dek
from app.main import app
from app.models import BankConnection, User
from app.routers import banking
from app.services.truelayer import truelayer_service


LIMIT_SECONDS = 20


def _run(scenario):
    """A scenario that gets stuck fails here instead of hanging the suite.
    Everything that blocks a thread below has a shorter limit of its own."""
    return asyncio.run(asyncio.wait_for(scenario, LIMIT_SECONDS))


async def _until(ready, *tasks):
    """Wait for `ready()`; a task that ended before it raises or fails here."""
    while not ready():
        assert not any(t.done() for t in tasks), [t.result() for t in tasks if t.done()]
        await asyncio.sleep(0.005)


def _user(db_session, name):
    """(user, their DEK, one connected bank), with the bank's text under their own key."""
    dek = generate_dek()
    user = User(email=f"{name}@example.com", hashed_password=get_password_hash("x"))
    db_session.add(user)
    db_session.commit()
    outer = current_dek.set(dek)
    try:
        bank = BankConnection(user_id=user.id, provider_id=f"ob-{name}", provider_name=name.upper(), access_token="a", refresh_token="r")
        db_session.add(bank)
        db_session.commit()
        return str(user.id), dek, str(bank.id)
    finally:
        current_dek.reset(outer)


def _headers(user_id, dek):
    return {"Authorization": "Bearer " + create_access_token({"sub": user_id}, session_version=0, dek=dek)}


def _calls(user_id, dek, bank_id):
    h = _headers(user_id, dek)
    return {
        "callback": ("GET", f"/callback?code=c&state={create_oauth_state(user_id, dek)}", {}),
        "sync/accounts": ("POST", "/sync/accounts", {"headers": h}),
        "sync/transactions": ("POST", "/sync/transactions", {"headers": h, "json": {}}),
        "sync": ("POST", "/sync", {"headers": h}),
        "disconnect": ("POST", "/disconnect", {"headers": h}),
        "connections": ("DELETE", f"/connections/{bank_id}", {"headers": h}),
    }


def _http(application=app):
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=application), base_url="http://t")


def _stub_banks(monkeypatch, seen):
    """Every TrueLayer entry point calls `seen()`, which may block as a slow query would."""
    async def accounts(connection, db, skip_token_refresh=False):
        seen()
        return []

    async def transactions(connection, db, **kwargs):
        seen()
        return 0

    async def revoke(access, refresh):
        seen()

    async def exchange(code):
        seen()
        return {"access_token": "a", "refresh_token": "r", "expires_in": 3600}

    async def provider(token):
        return {"provider_id": "ob-new", "display_name": "New Bank"}

    for name, stub in (("sync_accounts", accounts), ("sync_transactions", transactions), ("revoke_connection", revoke),
                       ("exchange_code_for_token", exchange), ("get_provider_info", provider)):
        monkeypatch.setattr(truelayer_service, name, stub)


@pytest.mark.parametrize("name", ["callback", "sync/accounts", "sync/transactions", "sync", "disconnect", "connections"])
def test_another_request_is_answered_while_a_bank_route_blocks(client, db_session, monkeypatch, name):
    method, path, kwargs = _calls(*_user(db_session, "blocker"))[name]
    blocking, answered = threading.Event(), threading.Event()
    in_time = []

    def block():
        blocking.set()
        in_time.append(answered.wait(3))

    _stub_banks(monkeypatch, block)

    async def scenario():
        async with _http() as http:
            slow = asyncio.create_task(http.request(method, f"/api/v1/banking{path}", **kwargs))
            await _until(blocking.is_set, slow)
            assert (await http.get("/api/v1/health")).status_code == 200
            answered.set()
            return await slow

    response = _run(scenario())
    assert response.status_code in (200, 307), response.text
    assert in_time and all(in_time), "the event loop was blocked until the bank route let go"


def test_every_async_bank_route_is_off_the_event_loop():
    """A new `async def` bank route must not bring the freeze back."""
    on_loop = [
        r.path for r in app.routes
        if isinstance(r, APIRoute) and r.endpoint.__module__ == banking.__name__
        and asyncio.iscoroutinefunction(r.endpoint)
        and r.endpoint.__code__.co_filename != off_loop.__file__
    ]
    assert on_loop == []


def test_each_request_sees_only_its_own_key():
    """Two people sync at the same moment, then someone without a key reuses the threads."""
    small = FastAPI(dependencies=[Depends(set_session_dek)])
    together = threading.Barrier(2, timeout=5)

    class NoDb:
        def rollback(self):
            pass

    @small.post("/bank")
    @off_loop.off_event_loop
    async def bank(db: Annotated[object, Depends(NoDb)], wait: bool = True):
        before = current_dek.get()
        if wait:
            together.wait()  # both threads are here at once
            assert current_dek.get() == before
        current_dek.set(b"set inside, as the callback does")
        return before and before.decode()

    people = [(str(uuid.UUID(int=n)), generate_dek()) for n in (1, 2)]

    async def scenario():
        async with _http(small) as http:
            both = await asyncio.gather(*(http.post("/bank", headers=_headers(*p)) for p in people))
            assert current_dek.get() == outer
            keyless = [await http.post("/bank?wait=false") for _ in range(3)]
            return [r.json() for r in both], [r.json() for r in keyless]

    outer = current_dek.get()
    both, keyless = _run(scenario())
    assert both == [dek.decode() for _, dek in people]
    assert keyless == [None, None, None]


@contextmanager
def _pooled_app(tmp_path):
    """A small app on a real pool of production's size, with one bank-like
    route and one ordinary route. Both sign in first, on the same session."""
    engine = create_engine(
        f"sqlite:///{tmp_path}/pool.db", connect_args={"check_same_thread": False},
        poolclass=QueuePool, pool_size=5, max_overflow=10, pool_timeout=3,
    )
    make = sessionmaker(bind=engine)

    def get_db():
        db = make()
        try:
            yield db
        finally:
            db.close()

    Db = Annotated[Session, Depends(get_db)]

    def signed_in(db: Db):
        db.execute(text("select 1"))

    small, running, peak = FastAPI(), [], []

    @small.post("/bank", dependencies=[Depends(signed_in)])
    @off_loop.off_event_loop
    async def bank(db: Db, refuse: bool = False):
        running.append(1)
        peak.append(len(running))
        try:
            if refuse:
                raise HTTPException(429, "busy", headers={"Retry-After": "7"})
            db.execute(text("select 1"))
            await asyncio.sleep(0.3)  # the bank: the connection stays held
            db.execute(text("select 1"))
        finally:
            running.pop()

    @small.get("/page", dependencies=[Depends(signed_in)])
    def page(db: Db):
        return db.execute(text("select 1")).scalar()

    try:
        yield small, engine, peak
    finally:
        engine.dispose()


def test_forty_syncs_at_once_leave_connections_for_everyone_else(tmp_path):
    with _pooled_app(tmp_path) as (small, engine, peak):
        async def scenario():
            async with _http(small) as http:
                syncs = [asyncio.create_task(http.post("/bank")) for _ in range(40)]
                await _until(lambda: len(peak) >= off_loop.BANK_THREADS)
                pages = [await http.get("/page") for _ in range(10)]
                still_syncing = sum(not s.done() for s in syncs)
                return pages, still_syncing, await asyncio.gather(*syncs)

        pages, still_syncing, syncs = _run(scenario())
        assert {r.status_code for r in syncs} == {200}
        assert {r.status_code for r in pages} == {200}
        assert still_syncing > 0
        assert max(peak) == off_loop.BANK_THREADS
        assert engine.pool.checkedout() == 0


def test_a_refusal_keeps_its_status_and_frees_the_thread(tmp_path):
    with _pooled_app(tmp_path) as (small, engine, _):
        async def scenario():
            async with _http(small) as http:
                refused = [await http.post("/bank?refuse=true") for _ in range(off_loop.BANK_THREADS + 1)]
                return refused, await http.post("/bank")

        refused, after = _run(scenario())
        assert {(r.status_code, r.headers["Retry-After"]) for r in refused} == {(429, "7")}
        assert after.status_code == 200
        assert engine.pool.checkedout() == 0


def test_a_request_dropped_midway_still_finishes_its_work(tmp_path):
    """Cancelling the request must neither stop the sync nor hand its session
    to the clean-up while the thread is still using it."""
    done, closed_after = threading.Event(), []
    small = FastAPI()

    class Db:
        def rollback(self):
            pass

        def close(self):
            closed_after.append(done.is_set())

    def get_db():
        db = Db()
        try:
            yield db
        finally:
            db.close()

    started = threading.Event()

    @small.post("/bank")
    @off_loop.off_event_loop
    async def bank(db: Annotated[object, Depends(get_db)]):
        started.set()
        await asyncio.sleep(0.2)
        done.set()

    async def scenario():
        async with _http(small) as http:
            async with anyio.create_task_group() as request:  # how the server's framework cancels
                request.start_soon(http.post, "/bank")
                await _until(started.is_set)
                request.cancel_scope.cancel()

    _run(scenario())
    assert done.is_set()
    assert False not in closed_after
