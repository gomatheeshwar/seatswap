"""Input PostgreSQL can't store must be refused with a 422, not end in a 500."""

import random

import pytest

STUDENT = {"reg_no": "TEST001", "name": "Asha"}
COURSE = {"code": "CS101", "title": "Python"}
OFFERING = {"faculty_name": "Dr. Rao", "slot_code": "A1", "capacity": 60}
SWAP = {"student_id": 1, "from_offering_id": 1, "to_offering_id": 2, "idempotency_key": "key"}

TEXT_FIELDS = [
    ("/students", STUDENT, "reg_no"),
    ("/students", STUDENT, "name"),
    ("/courses", COURSE, "code"),
    ("/courses", COURSE, "title"),
    ("/offerings", {**OFFERING, "course_id": 1}, "faculty_name"),
    ("/offerings", {**OFFERING, "course_id": 1}, "slot_code"),
    ("/swap-requests", SWAP, "idempotency_key"),
]


def random_text(length):
    # Random and 4 bytes a character: the most index space `length` characters can need.
    rng = random.Random(1)
    return "".join(chr(rng.randrange(0x20000, 0x2A000)) for _ in range(length))


@pytest.mark.parametrize("url, body, field", TEXT_FIELDS)
@pytest.mark.parametrize("bad", ["A\0B", random_text(10_000)], ids=["nul", "too long"])
def test_unstorable_text_is_refused(client, url, body, field, bad):
    response = client.post(url, json={**body, field: bad})

    assert response.status_code == 422
    assert response.json()["detail"][0]["loc"] == ["body", field]


def test_the_longest_text_allowed_can_be_stored(client):
    student = client.post("/students", json={"reg_no": random_text(50), "name": random_text(200)})
    course = client.post("/courses", json={"code": random_text(50), "title": random_text(200)})
    offering = client.post(
        "/offerings",
        json={**OFFERING, "course_id": course.json()["id"], "faculty_name": random_text(200)},
    )

    assert [r.status_code for r in (student, course, offering)] == [201, 201, 201]


@pytest.mark.parametrize("capacity, expected", [(2**31 - 1, 201), (2**31, 422)])
def test_capacity_must_fit_the_column(client, course_id, capacity, expected):
    response = client.post(
        "/offerings", json={**OFFERING, "course_id": course_id, "capacity": capacity}
    )

    assert response.status_code == expected
