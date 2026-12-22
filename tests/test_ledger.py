"""Tests for the registration ledger, called directly: no HTTP, just a database connection."""

import pytest

import ledger


def add_offering(db, course_id, faculty_name, capacity=1):
    return db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, %s, 'A1', %s)
        RETURNING id
        """,
        (course_id, faculty_name, capacity),
    ).fetchone()[0]


def add_student(db, reg_no):
    return db.execute(
        "INSERT INTO students (reg_no, name) VALUES (%s, %s) RETURNING id", (reg_no, reg_no)
    ).fetchone()[0]


def seats(db, offering_id):
    return db.execute(
        "SELECT seats_taken FROM offerings WHERE id = %s", (offering_id,)
    ).fetchone()[0]


def held_offering(db, student_id):
    row = db.execute(
        "SELECT offering_id FROM registrations WHERE student_id = %s", (student_id,)
    ).fetchone()
    return row and row[0]


@pytest.fixture
def ring(db, course_id):
    """Three full one-seat offerings x, y, z of one course, held by Asha, Ravi and Meera."""
    offerings = [add_offering(db, course_id, f"Dr. {n}") for n in "XYZ"]
    students = [add_student(db, name) for name in ("ASHA", "RAVI", "MEERA")]
    for student, offering in zip(students, offerings):
        ledger.place(db, student, offering)
    return offerings, students


# ---------- place ----------


def test_place_takes_a_seat(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")

    placed = ledger.place(db, student_id, x)

    assert placed.course_id == course_id
    assert held_offering(db, student_id) == x
    assert seats(db, x) == 1


def test_place_in_full_offering_is_refused(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao", capacity=0)

    with pytest.raises(ledger.OfferingFull):
        ledger.place(db, student_id, x)

    assert seats(db, x) == 0


def test_place_in_second_offering_of_a_course_gives_the_seat_back(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    y = add_offering(db, course_id, "Dr. Iyer")
    ledger.place(db, student_id, x)

    with pytest.raises(ledger.AlreadyInCourse):
        ledger.place(db, student_id, y)

    assert seats(db, y) == 0  # the savepoint undid the seat taken before the insert failed


def test_place_unknown_student_gives_the_seat_back(db, course_id):
    x = add_offering(db, course_id, "Dr. Rao")

    with pytest.raises(ledger.UnknownStudent):
        ledger.place(db, 999_999, x)

    assert seats(db, x) == 0


def test_place_clashing_offering_gives_the_seat_back(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")  # slot A1
    other_course = db.execute(
        "INSERT INTO courses (code, title) VALUES ('PHY101', 'Physics') RETURNING id"
    ).fetchone()[0]
    lab = db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, 'Dr. Iyer', 'L1+L2', 1) RETURNING id
        """,
        (other_course,),
    ).fetchone()[0]
    ledger.place(db, student_id, x)

    with pytest.raises(ledger.Clash):
        ledger.place(db, student_id, lab)

    assert seats(db, lab) == 0  # the savepoint undid the seat and the registration
    assert held_offering(db, student_id) == x


def test_place_unknown_offering(db, student_id):
    with pytest.raises(ledger.UnknownOffering):
        ledger.place(db, student_id, 999_999)


# ---------- remove ----------


def test_remove_gives_the_seat_back(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    placed = ledger.place(db, student_id, x)

    removed = ledger.remove(db, placed.registration_id)

    assert removed == (student_id, x)
    assert held_offering(db, student_id) is None
    assert seats(db, x) == 0


def test_remove_twice_is_refused(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    placed = ledger.place(db, student_id, x)
    ledger.remove(db, placed.registration_id)

    with pytest.raises(ledger.RegistrationNotFound):
        ledger.remove(db, placed.registration_id)

    assert seats(db, x) == 0


def test_remove_after_a_rotate_frees_the_seat_the_student_now_holds(db, ring):
    (x, y, z), (asha, ravi, meera) = ring
    ledger.rotate(db, [(asha, x, y), (ravi, y, x)])
    asha_registration = db.execute(
        "SELECT id FROM registrations WHERE student_id = %s", (asha,)
    ).fetchone()[0]

    removed = ledger.remove(db, asha_registration)

    assert removed == (asha, y)
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 0, 1)


def test_remove_leaves_swap_requests_alone(db, ring):
    """The ledger knows nothing about swap requests: cancelling them is the drop route's job."""
    (x, y, _), (asha, _, _) = ring
    db.execute(
        """
        INSERT INTO swap_requests (student_id, from_offering_id, to_offering_id, idempotency_key)
        VALUES (%s, %s, %s, 'asha-1')
        """,
        (asha, x, y),
    )
    asha_registration = db.execute(
        "SELECT id FROM registrations WHERE student_id = %s", (asha,)
    ).fetchone()[0]

    ledger.remove(db, asha_registration)

    assert db.execute("SELECT status FROM swap_requests").fetchone()[0] == "pending"


# ---------- rotate ----------


def test_rotate_two_full_offerings(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    ledger.rotate(db, [(asha, x, y), (ravi, y, x)])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [y, x, z]
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)


def test_rotate_three_full_offerings(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    ledger.rotate(db, [(asha, x, y), (ravi, y, z), (meera, z, x)])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [y, z, x]
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)


def test_rotate_refuses_unbalanced_moves(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    with pytest.raises(ValueError, match="unbalanced"):
        ledger.rotate(db, [(asha, x, y)])  # y would gain a student and x lose one

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]


def test_rotate_refuses_a_student_listed_twice(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    with pytest.raises(ValueError, match="more than one move"):
        ledger.rotate(db, [(asha, x, y), (asha, y, x)])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]


def test_rotate_undoes_every_move_if_one_fails(db, ring):
    """Ravi holds y, not z, so his move fails after Asha's has run: Asha's must be undone too."""
    (x, y, z), (asha, ravi, meera) = ring

    with pytest.raises(RuntimeError, match="does not hold"):
        ledger.rotate(db, [(asha, x, z), (ravi, z, x)])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)


def test_rotate_nothing(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    ledger.rotate(db, [])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]
