"""Run a bank route on a worker thread instead of the server's event loop.

The routes that talk to TrueLayer await the bank, but in between they do
ordinary blocking work: SQLAlchemy queries, decryption, rule matching. On the
event loop that work stops every other request on the worker, for as long as
it takes. `off_event_loop` gives each such request its own thread, and a
small event loop on that thread for its awaits.

- The thread runs in a copy of the request's context, so `current_dek` and
  `current_psu_ip` reach it, and nothing set there (the bank callback sets
  the DEK) outlives the request or is seen by another one.
- The session is used by one thread at a time, as with every `def` route.
- A client that goes away doesn't stop the thread (anyio shields the wait):
  a bank sync that has started runs to its end, which is what keeps a
  just-rotated token.
"""
import asyncio
import functools
from collections.abc import Awaitable, Callable
from typing import Any

from anyio import CapacityLimiter, to_thread

# How many bank requests run at once, per server process; the rest wait their
# turn. A bank request holds its database connection while it waits for the
# bank, so this must stay well below the pool (15, core/database.py): the
# connections left over keep everyone else's pages working however slow the
# banks are. These threads are also separate from the ones `def` routes use.
BANK_THREADS = 10
_bank_threads = CapacityLimiter(BANK_THREADS)


def off_event_loop(route: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
    """For an `async def` route with a `db` session parameter. Goes under
    `@router...`; FastAPI still sees the route's own signature."""

    @functools.wraps(route)
    async def run(**kwargs: Any) -> Any:
        # Signing in has already used the session, so it holds a connection.
        # Give it back before queueing, or the queue itself would drain the
        # pool. Its own limiter: the shared threads may all be waiting for a
        # connection, this one included.
        await to_thread.run_sync(kwargs["db"].rollback, limiter=CapacityLimiter(1))
        return await to_thread.run_sync(lambda: asyncio.run(route(**kwargs)), limiter=_bank_threads)

    return run
