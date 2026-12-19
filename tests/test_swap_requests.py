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


# ---------- POST /swap-requests and GET /swap-requests/{id} ----------


def register(client, student_id, offering_id):
    response = client.post(
        "/registrations", json={"student_id": student_id, "offering_id": offering_id}
    )
    assert response.status_code == 201
    return response.json()["id"]


def swap_body(student_id, from_id, to_id, key="key-1"):
    return {
        "student_id": student_id,
        "from_offering_id": from_id,
        "to_offering_id": to_id,
        "idempotency_key": key,
    }


def request_count(db):
    return db.execute("SELECT count(*) FROM swap_requests").fetchone()[0]


@pytest.fixture
def x_and_y(client, db, student_id, course_id):
    """Two offerings of the same course; the student holds x."""
    x = add_offering(db, course_id, "Dr. Rao")
    y = add_offering(db, course_id, "Dr. Iyer")
    register(client, student_id, x)
    return x, y


def test_create_swap_request_is_pending(client, db, student_id, x_and_y):
    x, y = x_and_y

    response = client.post("/swap-requests", json=swap_body(student_id, x, y))

    assert response.status_code == 201
    body = response.json()
    assert body == {**swap_body(student_id, x, y), "id": body["id"], "status": "pending"}
    row = db.execute(
        "SELECT student_id, from_offering_id, to_offering_id, status FROM swap_requests"
    ).fetchall()
    assert row == [(student_id, x, y, "pending")]


def test_get_swap_request(client, student_id, x_and_y):
    x, y = x_and_y
    created = client.post("/swap-requests", json=swap_body(student_id, x, y)).json()

    response = client.get(f"/swap-requests/{created['id']}")

    assert response.status_code == 200
    assert response.json() == created


def test_get_unknown_swap_request(client):
    response = client.get("/swap-requests/999")

    assert response.status_code == 404


def test_retry_with_same_key_returns_original(client, db, student_id, x_and_y):
    x, y = x_and_y
    first = client.post("/swap-requests", json=swap_body(student_id, x, y))

    retry = client.post("/swap-requests", json=swap_body(student_id, x, y))

    assert retry.status_code == 200
    assert retry.json() == first.json()
    assert request_count(db) == 1


def test_retry_after_student_left_from_offering_returns_original(
    client, db, student_id, x_and_y
):
    """A retry is answered from the stored request, not re-validated against today's state."""
    x, y = x_and_y
    first = client.post("/swap-requests", json=swap_body(student_id, x, y))
    registration_id = db.execute("SELECT id FROM registrations").fetchone()[0]
    assert client.delete(f"/registrations/{registration_id}").status_code == 204

    retry = client.post("/swap-requests", json=swap_body(student_id, x, y))

    assert retry.status_code == 200
    assert retry.json() == first.json()


def test_same_key_for_different_request_is_rejected(client, db, student_id, course_id, x_and_y):
    x, y = x_and_y
    z = add_offering(db, course_id, "Dr. Khan")
    client.post("/swap-requests", json=swap_body(student_id, x, y))

    response = client.post("/swap-requests", json=swap_body(student_id, x, z))

    assert response.status_code == 409
    assert request_count(db) == 1


def test_second_pending_request_from_same_offering_via_api(
    client, db, student_id, course_id, x_and_y
):
    x, y = x_and_y
    z = add_offering(db, course_id, "Dr. Khan")
    client.post("/swap-requests", json=swap_body(student_id, x, y, key="key-1"))

    response = client.post("/swap-requests", json=swap_body(student_id, x, z, key="key-2"))

    assert response.status_code == 409
    assert request_count(db) == 1


def test_student_must_hold_from_offering(client, db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    y = add_offering(db, course_id, "Dr. Iyer")

    response = client.post("/swap-requests", json=swap_body(student_id, x, y))

    assert response.status_code == 409
    assert request_count(db) == 0


def test_unknown_to_offering_is_rejected(client, db, student_id, x_and_y):
    x, _ = x_and_y

    response = client.post("/swap-requests", json=swap_body(student_id, x, 999))

    assert response.status_code == 400
    assert request_count(db) == 0


def test_to_offering_in_other_course_is_rejected(client, db, student_id, x_and_y):
    x, _ = x_and_y
    other_course = db.execute(
        "INSERT INTO courses (code, title) VALUES ('MATH201', 'Calculus') RETURNING id"
    ).fetchone()[0]
    other = add_offering(db, other_course, "Dr. Rao")

    response = client.post("/swap-requests", json=swap_body(student_id, x, other))

    assert response.status_code == 400
    assert request_count(db) == 0


def test_same_from_and_to_is_rejected(client, db, student_id, x_and_y):
    x, _ = x_and_y

    response = client.post("/swap-requests", json=swap_body(student_id, x, x))

    assert response.status_code == 422
    assert request_count(db) == 0


@pytest.mark.parametrize(
    "changes",
    [
        {"idempotency_key": "   "},
        {"idempotency_key": "k" * 201},
        {"student_id": 0},
        {"status": "executed"},  # clients must not set the status
    ],
)
def test_invalid_swap_request_is_not_inserted(client, db, student_id, x_and_y, changes):
    x, y = x_and_y

    response = client.post("/swap-requests", json={**swap_body(student_id, x, y), **changes})

    assert response.status_code == 422
    assert request_count(db) == 0
