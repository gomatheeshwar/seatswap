from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"), interpolate=False)


def get_connection() -> psycopg.Connection:
    """Open a connection using PostgreSQL's PG* environment variables."""
    return psycopg.connect(connect_timeout=5)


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
