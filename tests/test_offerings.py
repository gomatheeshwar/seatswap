import pytest


@pytest.fixture
def course_id(db):
    """Every offering needs a course, so insert one directly into the test database."""
    return db.execute(
        "INSERT INTO courses (code, title) VALUES ('CS101', 'Beginner''s Python') RETURNING id"
    ).fetchone()[0]


def offering_payload(course_id, /, **changes):
    """A valid request body; tests override only the fields they care about."""
    payload = {
        "course_id": course_id,
        "faculty_name": "Dr. Rao",
        "slot_code": "A1",
        "capacity": 60,
    }
    payload.update(changes)
    return payload


def test_create_offering(client, db, course_id):
    response = client.post(
        "/offerings",
        json=offering_payload(course_id, faculty_name=" Dr. Rao ", slot_code=" A1 "),
    )

    assert response.status_code == 201
    row = db.execute(
        "SELECT id, course_id, faculty_name, slot_code, capacity, seats_taken FROM offerings"
    ).fetchone()
    assert row is not None
    assert row[1:] == (course_id, "Dr. Rao", "A1", 60, 0)
    assert response.json() == {
        "id": row[0],
        "course_id": course_id,
        "faculty_name": "Dr. Rao",
        "slot_code": "A1",
        "capacity": 60,
        "seats_taken": 0,
    }


def test_duplicate_offering_is_rejected(client, db, course_id):
    first = client.post("/offerings", json=offering_payload(course_id))
    assert first.status_code == 201

    duplicate = client.post("/offerings", json=offering_payload(course_id, capacity=10))

    assert duplicate.status_code == 409
    assert duplicate.json() == {
        "detail": "Offering already exists for this course, faculty and slot"
    }
    assert db.execute("SELECT capacity FROM offerings").fetchall() == [(60,)]


def test_same_slot_with_different_faculty_is_allowed(client, db, course_id):
    # In FFCS, two faculties can teach the same course in the same slot.
    first = client.post("/offerings", json=offering_payload(course_id))
    second = client.post(
        "/offerings", json=offering_payload(course_id, faculty_name="Dr. Iyer")
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert db.execute("SELECT count(*) FROM offerings").fetchone() == (2,)


def test_unknown_course_is_rejected(client, db):
    response = client.post("/offerings", json=offering_payload(999_999))

    assert response.status_code == 400
    assert response.json() == {"detail": "Course ID does not exist"}
    # This query only works if the savepoint rolled back the failed INSERT.
    # Without it, Postgres would refuse every query in this transaction.
    assert db.execute("SELECT count(*) FROM offerings").fetchone() == (0,)


@pytest.mark.parametrize(
    "changes",
    [
        {"capacity": -1},
        {"course_id": 0},
        {"faculty_name": "   "},
        {"slot_code": ""},
        {"seats_taken": 5},  # clients must not set seats_taken
    ],
)
def test_invalid_offering_is_not_inserted(client, db, course_id, changes):
    response = client.post("/offerings", json=offering_payload(course_id, **changes))

    assert response.status_code == 422
    assert db.execute("SELECT count(*) FROM offerings").fetchone() == (0,)
