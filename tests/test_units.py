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
