import asyncio
from pathlib import Path
from weakref import WeakKeyDictionary

import psycopg
from dotenv import load_dotenv
from psycopg_pool import ConnectionPool

REPO = Path(__file__).resolve().parent
# The generic engine first, then the data for one registration system (VIT's timetable).
SCHEMA_FILES = (REPO / "schema.sql", REPO / "seeds" / "vit_timetable.sql")

load_dotenv(REPO / ".env", interpolate=False)


def get_connection() -> psycopg.Connection:
    """Open a connection using PostgreSQL's PG* environment variables."""
    return psycopg.connect(connect_timeout=5)


# PostgreSQL allows 100 connections in total. This also stays below the 40 worker threads FastAPI runs
# endpoints on, so a request that holds a connection never has to wait for a thread.
POOL_SIZE = 30


def make_pool() -> ConnectionPool:
    """Connections that requests borrow and give back, because opening one takes longer than using it.

    It opens them as they are needed. `check` replaces one that broke, say because PostgreSQL restarted.
    While PostgreSQL can't be reached, a request gives up after 10 seconds (PoolTimeout). The pool waits
    longer before each new try, so it starts over after 5 seconds: by default the waits would grow for
    5 minutes, and requests would go on failing long after PostgreSQL was back.
    """
    return ConnectionPool(
        kwargs={"connect_timeout": 5},
        min_size=0,
        max_size=POOL_SIZE,
        check=ConnectionPool.check_connection,
        timeout=10,
        reconnect_timeout=5,
        open=False,
    )


class Slots:
    """A FastAPI dependency that lets at most `count` requests past at once; the others wait their turn.

    A waiting request is only a paused coroutine: it holds no thread and no connection.
    """

    def __init__(self, count: int):
        self.count = count
        # A semaphore belongs to one event loop. The server has one; the tests start many.
        self._by_loop: WeakKeyDictionary = WeakKeyDictionary()

    async def __call__(self):
        semaphore = self._by_loop.setdefault(asyncio.get_running_loop(), asyncio.Semaphore(self.count))
        async with semaphore:
            yield


def load_schema(conn: psycopg.Connection) -> None:
    """Create every table and load the seed data into the connection's current search_path."""
    for path in SCHEMA_FILES:
        conn.execute(path.read_text(encoding="utf-8"))


if __name__ == "__main__":
    try:
        with get_connection() as conn:
            print(f"Connected to {conn.info.dbname} as {conn.info.user}.")
            tables = conn.execute(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' ORDER BY tablename"
            )
            print("Public tables:", ", ".join(name for (name,) in tables))
    except psycopg.OperationalError as error:
        raise SystemExit(f"Database connection failed: {error}") from None
