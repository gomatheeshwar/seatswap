from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from db import get_connection
from main import app, get_db


@pytest.fixture
def db():
    schema = Path(__file__).resolve().parents[1] / "schema.sql"
    with get_connection() as conn, conn.transaction(force_rollback=True):
        # Keep all test tables and ID sequences separate from the public schema.
        conn.execute("CREATE SCHEMA seatswap_test")
        conn.execute("SET LOCAL search_path TO seatswap_test")
        conn.execute(schema.read_text(encoding="utf-8"))
        yield conn


@pytest.fixture
def course_id(db):
    """A course inserted directly into the test database."""
    return db.execute(
        "INSERT INTO courses (code, title) VALUES ('CS101', 'Beginner''s Python') RETURNING id"
    ).fetchone()[0]


@pytest.fixture
def student_id(db):
    """A student inserted directly into the test database."""
    return db.execute(
        "INSERT INTO students (reg_no, name) VALUES ('TEST001', 'Asha') RETURNING id"
    ).fetchone()[0]


@pytest.fixture
def client(db):
    app.dependency_overrides[get_db] = lambda: db
    try:
        with TestClient(app) as client:
            yield client
    finally:
        del app.dependency_overrides[get_db]
