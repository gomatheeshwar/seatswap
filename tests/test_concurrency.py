"""Concurrency tests: many requests at the same moment, each on its own database connection.

The other tests run one request at a time inside a single rolled-back transaction. That
can't test locking, because locks only matter between *different* connections, and other
connections can't see uncommitted data. So these tests build their own schema, COMMIT the
setup data so every connection can see it, send requests from many threads at once, and
drop the schema afterwards.
"""

import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from db import get_connection
from main import app, get_db

STUDENTS = 50


def own_connection():
    """Like get_db, but points each request's fresh connection at the concurrency schema."""
    with get_connection() as conn:
        conn.execute("SET search_path TO seatswap_concurrency")
        conn.commit()  # end the transaction SET started; the setting stays for this connection
        yield conn


@pytest.fixture
def committed_db():
    """A real, committed schema every connection can see. Dropped when the test ends."""
    schema = Path(__file__).resolve().parents[1] / "schema.sql"
    with get_connection() as conn:
        # IF EXISTS: clean up if an earlier run was killed before it could drop the schema.
        conn.execute("DROP SCHEMA IF EXISTS seatswap_concurrency CASCADE")
        conn.execute("CREATE SCHEMA seatswap_concurrency")
        conn.execute("SET search_path TO seatswap_concurrency")
        conn.execute(schema.read_text(encoding="utf-8"))
        conn.commit()
        app.dependency_overrides[get_db] = own_connection
        try:
            yield conn
        finally:
            del app.dependency_overrides[get_db]
            conn.rollback()
            conn.execute("DROP SCHEMA seatswap_concurrency CASCADE")
            conn.commit()


def add_offering(db, capacity):
    """Insert a course and one offering of it; return (course_id, offering_id)."""
    course_id = db.execute(
        "INSERT INTO courses (code, title) VALUES ('CS101', 'Python') RETURNING id"
    ).fetchone()[0]
    offering_id = db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, 'Dr. Rao', 'A1', %s)
        RETURNING id
        """,
        (course_id, capacity),
    ).fetchone()[0]
    return course_id, offering_id


def add_students(db, count):
    return [
        db.execute(
            "INSERT INTO students (reg_no, name) VALUES (%s, %s) RETURNING id",
            (f"RACE{n:03}", f"Student {n}"),
        ).fetchone()[0]
        for n in range(count)
    ]


def seats_taken(db, offering_id):
    return db.execute(
        "SELECT seats_taken FROM offerings WHERE id = %s", (offering_id,)
    ).fetchone()[0]


@pytest.mark.parametrize("capacity", [1, 5])
def test_many_students_race_for_limited_seats(committed_db, capacity):
    db = committed_db
    _, offering_id = add_offering(db, capacity)
    student_ids = add_students(db, STUDENTS)
    db.commit()  # make the setup visible to the other connections

    # Every thread waits here until all of them have arrived, then they all go at once.
    start = Barrier(STUDENTS, timeout=30)

    def register(student_id):
        client = TestClient(app)  # one client per thread, so requests really run side by side
        start.wait()
        response = client.post(
            "/registrations", json={"student_id": student_id, "offering_id": offering_id}
        )
        return response.status_code

    with ThreadPoolExecutor(max_workers=STUDENTS) as pool:
        statuses = Counter(pool.map(register, student_ids))

    # Exactly `capacity` students win; everyone else is told the offering is full.
    assert statuses == {201: capacity, 409: STUDENTS - capacity}
    assert seats_taken(db, offering_id) == capacity
    assert db.execute("SELECT count(*) FROM registrations").fetchone()[0] == capacity


DROPPERS = 20


def wait_until_blocked(db, count, timeout=30):
    """Wait until `count` connections are stuck waiting for a row lock."""
    deadline = time.monotonic() + timeout
    while True:
        waiting = db.execute(
            """
            SELECT count(*) FROM pg_stat_activity
            WHERE datname = current_database() AND wait_event_type = 'Lock'
            """
        ).fetchone()[0]
        db.rollback()  # pg_stat_activity is frozen within a transaction; start fresh each time
        if waiting >= count:
            return
        if time.monotonic() > deadline:
            raise TimeoutError(f"only {waiting} of {count} requests reached the lock")
        time.sleep(0.05)


@pytest.mark.parametrize("other_students", [0, 3])
def test_simultaneous_drops_of_one_registration(committed_db, other_students):
    """Many requests drop the same registration at once: one succeeds, the rest get 404.

    With other_students=0 the offering's last seat is the one being dropped, which is the
    case where a wrong design would push seats_taken below 0.
    """
    db = committed_db
    course_id, offering_id = add_offering(db, capacity=10)
    target, *others = [
        db.execute(
            """
            INSERT INTO registrations (student_id, course_id, offering_id)
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (student_id, course_id, offering_id),
        ).fetchone()[0]
        for student_id in add_students(db, 1 + other_students)
    ]
    db.execute(
        "UPDATE offerings SET seats_taken = %s WHERE id = %s",
        (1 + other_students, offering_id),
    )
    db.commit()

    def drop(_):
        # A server error comes back as a 500 status we can count, instead of an exception.
        client = TestClient(app, raise_server_exceptions=False)
        return client.delete(f"/registrations/{target}").status_code

    # A plain race almost never lines up: one drop finishes in milliseconds, long before
    # the others have even connected. So force the worst timing. This connection holds
    # the offering's row lock, every drop reads the registration and then queues up
    # behind the lock, and only then is the lock released.
    with get_connection() as blocker:
        blocker.execute(
            "SELECT 1 FROM seatswap_concurrency.offerings WHERE id = %s FOR UPDATE",
            (offering_id,),
        )
        with ThreadPoolExecutor(max_workers=DROPPERS) as pool:
            results = pool.map(drop, range(DROPPERS))
            wait_until_blocked(db, DROPPERS)
            blocker.commit()  # release the lock: the queued drops now run one at a time
            statuses = Counter(results)

    assert statuses == {204: 1, 404: DROPPERS - 1}
    assert seats_taken(db, offering_id) == other_students
    assert db.execute("SELECT count(*) FROM registrations").fetchone()[0] == other_students
