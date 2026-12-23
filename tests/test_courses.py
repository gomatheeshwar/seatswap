def test_create_course(client, db):
    response = client.post(
        "/courses", json={"code": " CS101 ", "title": " Beginner's Python "}
    )

    assert response.status_code == 201
    row = db.execute("SELECT id, code, title FROM courses").fetchone()
    assert row is not None
    assert row[1:] == ("CS101", "Beginner's Python")
    assert response.json() == {"id": row[0], "code": "CS101", "title": "Beginner's Python", "theory_course_id": None}


def test_duplicate_course(client, db):
    db.execute(
        "INSERT INTO courses (code, title) VALUES (%s, %s)",
        ("CS101", "Beginner's Python"),
    )

    response = client.post(
        "/courses", json={"code": " CS101 ", "title": "Advanced Python"}
    )

    assert response.status_code == 409
    assert response.json() == {"detail": "Course code already exists"}

    rows = db.execute("SELECT code, title FROM courses").fetchall()
    assert rows == [("CS101", "Beginner's Python")]
