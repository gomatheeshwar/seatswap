import psycopg
import pytest


def add_offering(db, course_id, faculty_name):
    return db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, %s, 'A1', 60)
        RETURNING id
        """,
        (course_id, faculty_name),
    ).fetchone()[0]


def add_request(db, student_id, from_id, to_id, key, status="pending"):
    db.execute(
        """
        INSERT INTO swap_requests (student_id, from_offering_id, to_offering_id, status, idempotency_key)
        VALUES (%s, %s, %s, %s, %s)
        """,
        (student_id, from_id, to_id, status, key),
    )


def test_second_pending_request_from_same_offering_is_rejected(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    y = add_offering(db, course_id, "Dr. Iyer")
    z = add_offering(db, course_id, "Dr. Khan")
    add_request(db, student_id, x, y, "key-1")

    # Savepoint, so the failed insert doesn't abort the test's transaction.
    with pytest.raises(psycopg.errors.UniqueViolation), db.transaction():
        add_request(db, student_id, x, z, "key-2")


@pytest.mark.parametrize("finished", ["executed", "cancelled", "expired"])
def test_finished_request_does_not_block_a_new_one(db, student_id, course_id, finished):
    x = add_offering(db, course_id, "Dr. Rao")
    y = add_offering(db, course_id, "Dr. Iyer")
    add_request(db, student_id, x, y, "key-1", status=finished)

    add_request(db, student_id, x, y, "key-2")

    pending = db.execute(
        "SELECT count(*) FROM swap_requests WHERE status = 'pending'"
    ).fetchone()[0]
    assert pending == 1
