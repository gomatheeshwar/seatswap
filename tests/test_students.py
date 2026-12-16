import pytest


def test_create_student(client, db):
    response = client.post("/students", json={"reg_no": " TEST001 ", "name": " Asha "})

    assert response.status_code == 201
    row = db.execute("SELECT id, reg_no, name FROM students").fetchone()
    assert row is not None
    assert row[1:] == ("TEST001", "Asha")
    assert response.json() == {"id": row[0], "reg_no": "TEST001", "name": "Asha"}


def test_duplicate_registration_preserves_original_student(client, db):
    first = client.post("/students", json={"reg_no": "TEST001", "name": "Asha"})
    assert first.status_code == 201

    duplicate = client.post("/students", json={"reg_no": "TEST001", "name": "Sam"})

    assert duplicate.status_code == 409
    assert db.execute("SELECT name FROM students").fetchall() == [("Asha",)]


@pytest.mark.parametrize(
    "payload",
    [
        {"name": "Asha"},
        {"reg_no": "TEST001"},
        {"reg_no": "  ", "name": "Asha"},
        {"reg_no": "TEST001", "name": ""},
    ],
)
def test_invalid_student_is_not_inserted(client, db, payload):
    response = client.post("/students", json=payload)

    assert response.status_code == 422
    assert db.execute("SELECT count(*) FROM students").fetchone() == (0,)
