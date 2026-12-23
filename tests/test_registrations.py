import pytest


def add_offering(db, course_id, faculty_name="Dr. Rao", slot_code="A1", capacity=60):
    return db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, %s, %s, %s)
        RETURNING id
        """,
        (course_id, faculty_name, slot_code, capacity),
    ).fetchone()[0]


def add_course(db, code):
    return db.execute(
        "INSERT INTO courses (code, title) VALUES (%s, %s) RETURNING id", (code, code)
    ).fetchone()[0]


def meetings(db, student_id):
    """The student's saved class times as (start, end) minute pairs, earliest first."""
    rows = db.execute(
        """
        SELECT lower(minutes), upper(minutes) FROM registration_meetings
        WHERE student_id = %s ORDER BY minutes
        """,
        (student_id,),
    ).fetchall()
    return [tuple(row) for row in rows]


def add_student(db, reg_no):
    return db.execute(
        "INSERT INTO students (reg_no, name) VALUES (%s, %s) RETURNING id",
        (reg_no, f"Student {reg_no}"),
    ).fetchone()[0]


def seats_taken(db, offering_id):
    return db.execute(
        "SELECT seats_taken FROM offerings WHERE id = %s", (offering_id,)
    ).fetchone()[0]


def registration_count(db):
    return db.execute("SELECT count(*) FROM registrations").fetchone()[0]


def register(client, student_id, offering_id):
    return client.post(
        "/registrations", json={"student_id": student_id, "offering_id": offering_id}
    )


# ---------- register ----------


def test_register_takes_a_seat(client, db, student_id, course_id):
    offering_id = add_offering(db, course_id)

    response = register(client, student_id, offering_id)

    assert response.status_code == 201
    row = db.execute(
        "SELECT id, student_id, course_id, offering_id FROM registrations"
    ).fetchone()
    assert row is not None
    assert row[1:] == (student_id, course_id, offering_id)
    assert response.json() == {
        "id": row[0],
        "student_id": student_id,
        "offering_id": offering_id,
        "course_id": course_id,
        "lab": None,
    }
    assert seats_taken(db, offering_id) == 1


def test_full_offering_is_rejected(client, db, student_id, course_id):
    offering_id = add_offering(db, course_id, capacity=1)
    assert register(client, student_id, offering_id).status_code == 201

    late_student = add_student(db, "TEST002")
    response = register(client, late_student, offering_id)

    assert response.status_code == 409
    assert response.json() == {"detail": "Offering is full"}
    assert seats_taken(db, offering_id) == 1
    assert registration_count(db) == 1


def test_zero_capacity_offering_is_full(client, db, student_id, course_id):
    offering_id = add_offering(db, course_id, capacity=0)

    response = register(client, student_id, offering_id)

    assert response.status_code == 409
    assert seats_taken(db, offering_id) == 0


def test_second_offering_in_same_course_is_rejected_and_seat_returned(
    client, db, student_id, course_id
):
    first = add_offering(db, course_id, faculty_name="Dr. Rao")
    second = add_offering(db, course_id, faculty_name="Dr. Iyer")
    assert register(client, student_id, first).status_code == 201

    response = register(client, student_id, second)

    assert response.status_code == 409
    assert response.json() == {"detail": "Student is already registered for this course"}
    # The UPDATE took a seat in `second` before the INSERT failed.
    # The savepoint rollback must have given it back.
    assert seats_taken(db, second) == 0
    assert registration_count(db) == 1


def test_unknown_student_is_rejected_and_seat_returned(client, db, course_id):
    offering_id = add_offering(db, course_id)

    response = register(client, 999_999, offering_id)

    assert response.status_code == 400
    assert response.json() == {"detail": "Student does not exist"}
    assert seats_taken(db, offering_id) == 0
    assert registration_count(db) == 0


def test_unknown_offering_is_rejected(client, db, student_id):
    response = register(client, student_id, 999_999)

    assert response.status_code == 400
    assert response.json() == {"detail": "Offering does not exist"}
    assert registration_count(db) == 0


# ---------- timetable clashes ----------


def test_register_saves_the_class_times(client, db, student_id, course_id):
    offering_id = add_offering(db, course_id, slot_code="A1")

    assert register(client, student_id, offering_id).status_code == 201

    # A1 is Mon 08:00-08:50 and Wed 08:55-09:45, in minutes since Monday 00:00.
    assert meetings(db, student_id) == [(480, 530), (3415, 3465)]


def test_clashing_course_is_rejected_and_seat_returned(client, db, student_id, course_id):
    theory = add_offering(db, course_id, slot_code="A1")  # Mon 08:00-08:50, ...
    lab = add_offering(db, add_course(db, "PHY101"), slot_code="L1+L2")  # Mon 08:00-09:40
    assert register(client, student_id, theory).status_code == 201

    response = register(client, student_id, lab)

    assert response.status_code == 409
    assert response.json() == {"detail": "Offering clashes with the student's timetable"}
    assert seats_taken(db, lab) == 0
    assert registration_count(db) == 1
    assert meetings(db, student_id) == [(480, 530), (3415, 3465)]


def test_courses_that_do_not_clash_can_both_be_registered(client, db, student_id, course_id):
    a1 = add_offering(db, course_id, slot_code="A1")
    f1 = add_offering(db, add_course(db, "MAT101"), slot_code="F1")  # right after A1, on both days

    assert register(client, student_id, a1).status_code == 201
    assert register(client, student_id, f1).status_code == 201
    assert len(meetings(db, student_id)) == 4


def test_two_students_can_take_the_same_class(client, db, student_id, course_id):
    offering_id = add_offering(db, course_id, slot_code="A1")
    other = add_student(db, "TEST002")

    assert register(client, student_id, offering_id).status_code == 201
    assert register(client, other, offering_id).status_code == 201


def test_drop_frees_the_times_for_a_clashing_course(client, db, student_id, course_id):
    theory = add_offering(db, course_id, slot_code="A1")
    lab = add_offering(db, add_course(db, "PHY101"), slot_code="L1+L2")
    registration_id = register(client, student_id, theory).json()["id"]

    assert client.delete(f"/registrations/{registration_id}").status_code == 204
    assert register(client, student_id, lab).status_code == 201
    assert meetings(db, student_id) == [(480, 530), (530, 580)]


@pytest.mark.parametrize(
    "payload",
    [
        {"student_id": 1},
        {"offering_id": 1},
        {"student_id": 0, "offering_id": 1},
        {"student_id": 1, "offering_id": 1, "course_id": 1},  # server decides course_id
    ],
)
def test_invalid_registration_is_not_inserted(client, db, payload):
    response = client.post("/registrations", json=payload)

    assert response.status_code == 422
    assert registration_count(db) == 0


# ---------- drop ----------


def test_drop_frees_the_seat(client, db, student_id, course_id):
    offering_id = add_offering(db, course_id, capacity=1)
    registration_id = register(client, student_id, offering_id).json()["id"]

    response = client.delete(f"/registrations/{registration_id}")

    assert response.status_code == 204
    assert response.content == b""
    assert registration_count(db) == 0
    assert seats_taken(db, offering_id) == 0

    # The freed seat can be taken by someone else.
    other_student = add_student(db, "TEST002")
    assert register(client, other_student, offering_id).status_code == 201


def test_drop_unknown_registration(client, db):
    response = client.delete("/registrations/999999")

    assert response.status_code == 404
    assert response.json() == {"detail": "Registration does not exist"}


def test_dropping_twice_frees_only_one_seat(client, db, student_id, course_id):
    offering_id = add_offering(db, course_id)
    registration_id = register(client, student_id, offering_id).json()["id"]

    first = client.delete(f"/registrations/{registration_id}")
    second = client.delete(f"/registrations/{registration_id}")

    assert first.status_code == 204
    assert second.status_code == 404
    assert seats_taken(db, offering_id) == 0
