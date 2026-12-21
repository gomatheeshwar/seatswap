from pathlib import Path

import psycopg
from dotenv import load_dotenv

REPO = Path(__file__).resolve().parent
# The generic engine first, then the data for one registration system (VIT's timetable).
SCHEMA_FILES = (REPO / "schema.sql", REPO / "seeds" / "vit_timetable.sql")

load_dotenv(REPO / ".env", interpolate=False)


def get_connection() -> psycopg.Connection:
    """Open a connection using PostgreSQL's PG* environment variables."""
    return psycopg.connect(connect_timeout=5)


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
