"""Theory and lab: how a lab is tied to its theory class, and registering for and dropping both as one unit."""

from types import SimpleNamespace

import psycopg
import pytest


def post_course(client, code, theory_course_id=None):
    body = {"code": code, "title": code}
    if theory_course_id is not None:
        body["theory_course_id"] = theory_course_id
    return client.post("/courses", json=body)


def post_offering(client, course_id, faculty_name, slot_code, theory_offering_id=None, capacity=2):
    body = {
        "course_id": course_id,
        "faculty_name": faculty_name,
        "slot_code": slot_code,
        "capacity": capacity,
    }
    if theory_offering_id is not None:
        body["theory_offering_id"] = theory_offering_id
    return client.post("/offerings", json=body)


def created(response):
    assert response.status_code == 201, response.text
    return response.json()["id"]


def refused(response, status, detail):
    assert (response.status_code, response.json()) == (status, {"detail": detail})


@pytest.fixture
def bcse303(client):
    """BCSE303L (theory) with its lab course BCSE303P. Dr. P's theory class has two lab groups."""
    theory_course = created(post_course(client, "BCSE303L"))
    lab_course = created(post_course(client, "BCSE303P", theory_course))
    theory = created(post_offering(client, theory_course, "Dr. P", "B1+TB1"))
    return SimpleNamespace(
        theory_course=theory_course,
        lab_course=lab_course,
        theory=theory,
        lab_p=created(post_offering(client, lab_course, "Dr. P", "L39+L40", theory)),
        lab_s=created(post_offering(client, lab_course, "Dr. S", "L39+L40", theory)),
    )


# ---------- labs know their theory class ----------


def test_lab_course_and_lab_name_their_theory(client):
    theory_course = created(post_course(client, "BCSE303L"))
    lab_course = post_course(client, "BCSE303P", theory_course)
    assert lab_course.status_code == 201
    assert lab_course.json()["theory_course_id"] == theory_course

    theory = created(post_offering(client, theory_course, "Dr. P", "B1+TB1"))
    lab = post_offering(client, lab_course.json()["id"], "Dr. P", "L39+L40", theory)
    assert lab.status_code == 201
    assert lab.json()["theory_offering_id"] == theory


def test_unknown_theory_course(client):
    refused(post_course(client, "BCSE303P", 999), 400, "Theory course does not exist")


def test_lab_course_cannot_have_its_own_lab(client, bcse303):
    refused(
        post_course(client, "BCSE303X", bcse303.lab_course),
        400,
        "A lab course can't have a lab of its own",
    )


def test_theory_course_has_one_lab_course(client, bcse303):
    refused(
        post_course(client, "BCSE303X", bcse303.theory_course),
        409,
        "That course already has a lab course",
    )


def test_duplicate_lab_course_code_is_still_reported_as_the_code(client, bcse303):
    other = created(post_course(client, "PHY101L"))
    refused(post_course(client, "BCSE303P", other), 409, "Course code already exists")


def test_lab_must_name_its_theory_class(client, bcse303):
    refused(
        post_offering(client, bcse303.lab_course, "Dr. Q", "L41+L42"),
        400,
        "A lab must name its theory class",
    )


def test_only_a_lab_names_a_theory_class(client, bcse303):
    refused(
        post_offering(client, bcse303.theory_course, "Dr. Q", "C1", bcse303.theory),
        400,
        "Only a lab can have a theory class",
    )


@pytest.mark.parametrize("theory_exists", [True, False])
def test_theory_class_of_another_course(client, bcse303, theory_exists):
    other = created(post_offering(client, created(post_course(client, "MAT101")), "Dr. M", "C1"))
    refused(
        post_offering(client, bcse303.lab_course, "Dr. Q", "L41+L42", other if theory_exists else 999),
        400,
        "Theory class is not in this lab's theory course",
    )


def test_lab_overlapping_its_theory(client, bcse303):
    theory = created(post_offering(client, bcse303.theory_course, "Dr. Q", "B1"))
    refused(  # both have a class on Tuesday at 08:00
        post_offering(client, bcse303.lab_course, "Dr. Q", "L7+L8", theory),
        400,
        "Lab overlaps its theory class",
    )


def test_database_refuses_a_lab_tied_to_the_wrong_course(client, db, bcse303):
    """Even code that skips the API can't tie a lab to a class of another course."""
    math = created(post_course(client, "MAT101"))
    other = created(post_offering(client, math, "Dr. M", "C1"))

    for theory_course in (math, bcse303.theory_course):
        with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
            db.execute(
                """
                INSERT INTO offerings
                    (course_id, theory_course_id, theory_offering_id, faculty_name, slot_code, capacity)
                VALUES (%s, %s, %s, 'Dr. Q', 'L41+L42', 2)
                """,
                (bcse303.lab_course, theory_course, other),
            )


# ---------- register ----------


def register(client, student_id, offering_id, lab=None, **fields):
    body = {"student_id": student_id, "offering_id": offering_id, **fields}
    if lab is not None:
        body["lab_offering_id"] = lab
    return client.post("/registrations", json=body)


def add_student(db, reg_no):
    return db.execute(
        "INSERT INTO students (reg_no, name) VALUES (%s, %s) RETURNING id", (reg_no, reg_no)
    ).fetchone()[0]


def seats(db, *offering_ids):
    return [
        db.execute("SELECT seats_taken FROM offerings WHERE id = %s", (o,)).fetchone()[0]
        for o in offering_ids
    ]


def held(db, student_id):
    return {
        row[0]
        for row in db.execute(
            "SELECT offering_id FROM registrations WHERE student_id = %s", (student_id,)
        )
    }


def test_register_theory_with_lab(client, db, student_id, bcse303):
    response = register(client, student_id, bcse303.theory, bcse303.lab_s)

    assert response.status_code == 201
    registration_of = dict(db.execute("SELECT offering_id, id FROM registrations").fetchall())
    assert response.json() == {
        "id": registration_of[bcse303.theory],
        "student_id": student_id,
        "offering_id": bcse303.theory,
        "course_id": bcse303.theory_course,
        "lab": {
            "id": registration_of[bcse303.lab_s],
            "offering_id": bcse303.lab_s,
            "course_id": bcse303.lab_course,
        },
    }
    assert seats(db, bcse303.theory, bcse303.lab_p, bcse303.lab_s) == [1, 0, 1]


def test_theory_without_lab(client, db, student_id, bcse303):
    refused(
        register(client, student_id, bcse303.theory), 400, "Choose a lab for this theory class"
    )
    assert seats(db, bcse303.theory) == [0]


def test_theory_whose_labs_are_not_entered_yet(client, student_id, bcse303):
    """The course link makes a lab compulsory, even before this class has any lab."""
    theory = created(post_offering(client, bcse303.theory_course, "Dr. Q", "C1"))
    refused(register(client, student_id, theory), 400, "Choose a lab for this theory class")


@pytest.mark.parametrize("with_a_lab_too", [True, False])
def test_lab_without_theory(client, student_id, bcse303, with_a_lab_too):
    lab = bcse303.lab_s if with_a_lab_too else None
    refused(
        register(client, student_id, bcse303.lab_p, lab), 400, "Choose the theory class first"
    )


def test_lab_of_another_class(client, db, student_id, bcse303):
    other = created(post_offering(client, bcse303.theory_course, "Dr. Q", "C1"))
    refused(
        register(client, student_id, other, bcse303.lab_p),
        400,
        "Lab does not belong to this theory class",
    )
    refused(
        register(client, student_id, other, 999), 400, "Lab does not belong to this theory class"
    )
    assert seats(db, other, bcse303.lab_p) == [0, 0]


def test_one_part_course_with_a_lab(client, student_id, bcse303):
    beng = created(post_offering(client, created(post_course(client, "BENG102P")), "Dr. E", "C1"))
    refused(
        register(client, student_id, beng, bcse303.lab_p),
        400,
        "Lab does not belong to this theory class",
    )


def test_full_lab_leaves_theory_seat_free(client, db, student_id, bcse303):
    lab = created(
        post_offering(client, bcse303.lab_course, "Dr. Q", "L41+L42", bcse303.theory, capacity=0)
    )
    refused(
        register(client, student_id, bcse303.theory, lab), 409, f"Offering {lab} is full"
    )
    assert seats(db, bcse303.theory, lab) == [0, 0]


@pytest.mark.parametrize("part", ["theory", "lab_p"])
def test_repeater_takes_one_part(client, db, student_id, bcse303, part):
    offering = getattr(bcse303, part)

    response = register(client, student_id, offering, repeating=True)

    assert response.status_code == 201
    assert response.json()["offering_id"] == offering
    assert response.json()["lab"] is None
    assert held(db, student_id) == {offering}
    assert seats(db, bcse303.theory, bcse303.lab_p) == [part == "theory", part == "lab_p"]


def test_repeater_with_a_lab_too(client, student_id, bcse303):
    refused(
        register(client, student_id, bcse303.theory, bcse303.lab_p, repeating=True),
        400,
        "A repeating student registers for one part only",
    )


@pytest.mark.parametrize(("first", "second"), [("theory", "lab_p"), ("lab_p", "theory")])
def test_repeater_cannot_add_the_other_part(client, db, student_id, bcse303, first, second):
    first, second = getattr(bcse303, first), getattr(bcse303, second)
    created(register(client, student_id, first, repeating=True))

    refused(
        register(client, student_id, second, repeating=True),
        409,
        "Student already holds the other part of this course",
    )

    assert held(db, student_id) == {first}
    assert seats(db, second) == [0]


def test_repeater_cannot_take_both_parts_as_a_fresh_student_too(client, db, student_id, bcse303):
    created(register(client, student_id, bcse303.lab_p, repeating=True))

    refused(
        register(client, student_id, bcse303.theory, bcse303.lab_s),
        409,
        "Student is already registered for this course",
    )
    assert seats(db, bcse303.theory, bcse303.lab_s) == [0, 0]


# ---------- drop ----------


@pytest.mark.parametrize("named", ["theory", "lab"])
def test_dropping_either_part_drops_both(client, db, student_id, bcse303, named):
    body = register(client, student_id, bcse303.theory, bcse303.lab_p).json()
    # Another course must stay.
    beng = created(post_offering(client, created(post_course(client, "BENG102P")), "Dr. E", "C1"))
    created(register(client, student_id, beng))
    named_id, other_id = body["id"], body["lab"]["id"]
    if named == "lab":
        named_id, other_id = other_id, named_id

    assert client.delete(f"/registrations/{named_id}").status_code == 204

    assert held(db, student_id) == {beng}
    assert seats(db, bcse303.theory, bcse303.lab_p, beng) == [0, 0, 1]
    assert client.delete(f"/registrations/{other_id}").status_code == 404


def test_repeater_drop(client, db, student_id, bcse303):
    created(register(client, add_student(db, "RAVI"), bcse303.theory, bcse303.lab_p))
    registration_id = created(register(client, student_id, bcse303.theory, repeating=True))

    assert client.delete(f"/registrations/{registration_id}").status_code == 204

    assert held(db, student_id) == set()
    assert seats(db, bcse303.theory, bcse303.lab_p) == [1, 1]  # Ravi's


# ---------- a lab course added too late ----------


def test_lab_course_is_refused_once_students_hold_the_theory(client, student_id):
    """They couldn't add the lab without dropping the theory, and a trade would pass on half a course."""
    theory_course = created(post_course(client, "PHY101L"))
    theory = created(post_offering(client, theory_course, "Dr. B", "C1"))
    registration = created(register(client, student_id, theory))
    refusal = 409, "Students already hold or want a class of that theory course"

    refused(post_course(client, "PHY101P", theory_course), *refusal)

    assert client.delete(f"/registrations/{registration}").status_code == 204
    created(post_course(client, "PHY101P", theory_course))


def test_lab_course_is_refused_while_a_request_wants_the_theory(client, student_id):
    theory_course = created(post_course(client, "PHY101L"))
    theory = created(post_offering(client, theory_course, "Dr. B", "C1"))
    held_class = created(
        post_offering(client, created(post_course(client, "BENG102P")), "Dr. E", "D1")
    )
    created(register(client, student_id, held_class))
    body = {
        "student_id": student_id,
        "from_offering_id": held_class,
        "to_offering_id": theory,
        "idempotency_key": "wants-theory",
    }
    request = created(client.post("/swap-requests", json=body))

    refused(
        post_course(client, "PHY101P", theory_course),
        409,
        "Students already hold or want a class of that theory course",
    )

    assert client.post(f"/swap-requests/{request}/cancel").status_code == 200
    created(post_course(client, "PHY101P", theory_course))
