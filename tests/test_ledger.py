"""Tests for the registration ledger, called directly: no HTTP, just a database connection."""

import pytest

import ledger


def add_offering(db, course_id, faculty_name="Dr. Rao", capacity=1, slot_code="A1"):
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
        ledger.place(db, student, (offering,))
    return offerings, students


# ---------- place ----------


def test_place_takes_a_seat(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")

    [placed] = ledger.place(db, student_id, (x,))

    assert placed.course_id == course_id
    assert held_offering(db, student_id) == x
    assert seats(db, x) == 1


def test_place_in_full_offering_is_refused(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao", capacity=0)

    with pytest.raises(ledger.OfferingFull):
        ledger.place(db, student_id, (x,))

    assert seats(db, x) == 0


def test_place_in_second_offering_of_a_course_gives_the_seat_back(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    y = add_offering(db, course_id, "Dr. Iyer")
    ledger.place(db, student_id, (x,))

    with pytest.raises(ledger.AlreadyInCourse):
        ledger.place(db, student_id, (y,))

    assert seats(db, y) == 0  # the savepoint undid the seat taken before the insert failed


def test_place_unknown_student_gives_the_seat_back(db, course_id):
    x = add_offering(db, course_id, "Dr. Rao")

    with pytest.raises(ledger.UnknownStudent):
        ledger.place(db, 999_999, (x,))

    assert seats(db, x) == 0


def test_place_clashing_offering_gives_the_seat_back(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")  # slot A1
    lab = add_offering(db, add_course(db, "PHY101"), "Dr. Iyer", slot_code="L1+L2")
    ledger.place(db, student_id, (x,))

    with pytest.raises(ledger.Clash):
        ledger.place(db, student_id, (lab,))

    assert seats(db, lab) == 0  # the savepoint undid the seat and the registration
    assert held_offering(db, student_id) == x


def test_place_unknown_offering(db, student_id):
    with pytest.raises(ledger.UnknownOffering):
        ledger.place(db, student_id, (999_999,))


# ---------- remove ----------


def test_remove_gives_the_seat_back(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    [placed] = ledger.place(db, student_id, (x,))

    removed = ledger.remove(db, [placed.registration_id])

    assert removed == [(student_id, x)]
    assert held_offering(db, student_id) is None
    assert seats(db, x) == 0


def test_remove_twice_is_refused(db, student_id, course_id):
    x = add_offering(db, course_id, "Dr. Rao")
    [placed] = ledger.place(db, student_id, (x,))
    ledger.remove(db, [placed.registration_id])

    with pytest.raises(ledger.RegistrationNotFound):
        ledger.remove(db, [placed.registration_id])

    assert seats(db, x) == 0


def test_remove_after_a_rotate_frees_the_seat_the_student_now_holds(db, ring):
    (x, y, z), (asha, ravi, meera) = ring
    ledger.rotate(db, [(asha, (x,), (y,)), (ravi, (y,), (x,))])
    asha_registration = db.execute(
        "SELECT id FROM registrations WHERE student_id = %s", (asha,)
    ).fetchone()[0]

    removed = ledger.remove(db, [asha_registration])

    assert removed == [(asha, y)]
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

    ledger.remove(db, [asha_registration])

    assert db.execute("SELECT status FROM swap_requests").fetchone()[0] == "pending"


# ---------- rotate ----------


def test_rotate_two_full_offerings(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    ledger.rotate(db, [(asha, (x,), (y,)), (ravi, (y,), (x,))])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [y, x, z]
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)


def test_rotate_three_full_offerings(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    ledger.rotate(db, [(asha, (x,), (y,)), (ravi, (y,), (z,)), (meera, (z,), (x,))])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [y, z, x]
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)


def test_rotate_refuses_unbalanced_moves(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    with pytest.raises(ValueError, match="unbalanced"):
        ledger.rotate(db, [(asha, (x,), (y,))])  # y would gain a student and x lose one

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]


def test_rotate_refuses_a_student_listed_twice(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    with pytest.raises(ValueError, match="more than one move"):
        ledger.rotate(db, [(asha, (x,), (y,)), (asha, (y,), (x,))])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]


def test_rotate_undoes_every_move_if_one_fails(db, ring):
    """Ravi holds y, not z, so his move fails after Asha's has run: Asha's must be undone too."""
    (x, y, z), (asha, ravi, meera) = ring

    with pytest.raises(RuntimeError, match="does not hold"):
        ledger.rotate(db, [(asha, (x,), (z,)), (ravi, (z,), (x,))])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)


def meetings(db, student_id):
    """The student's saved class times as (start, end) minute pairs, earliest first."""
    return db.execute(
        """
        SELECT lower(minutes), upper(minutes) FROM registration_meetings
        WHERE student_id = %s ORDER BY minutes
        """,
        (student_id,),
    ).fetchall()


A1 = [(480, 530), (3415, 3465)]  # Mon 08:00-08:50, Wed 08:55-09:45
B1 = [(1920, 1970), (4855, 4905)]  # Tue 08:00-08:50, Thu 08:55-09:45


@pytest.fixture
def two_slots(db, course_id):
    """Full one-seat offerings x (A1) and y (B1) of one course, held by Asha and Ravi."""
    x = add_offering(db, course_id, "Dr. X", slot_code="A1")
    y = add_offering(db, course_id, "Dr. Y", slot_code="B1")
    asha, ravi = add_student(db, "ASHA"), add_student(db, "RAVI")
    ledger.place(db, asha, (x,))
    ledger.place(db, ravi, (y,))
    return x, y, asha, ravi


def test_rotate_replaces_the_class_times(db, two_slots):
    x, y, asha, ravi = two_slots
    assert (meetings(db, asha), meetings(db, ravi)) == (A1, B1)

    ledger.rotate(db, [(asha, (x,), (y,)), (ravi, (y,), (x,))])

    assert (meetings(db, asha), meetings(db, ravi)) == (B1, A1)


def test_rotate_into_a_clash_moves_nobody(db, two_slots):
    """Ravi also has a lab over A1, so he can't take x; Asha, who could move, stays put too."""
    x, y, asha, ravi = two_slots
    lab = add_offering(db, add_course(db, "PHY101"), "Dr. Bose", slot_code="L1+L2")
    ledger.place(db, ravi, (lab,))
    before = meetings(db, ravi)

    with pytest.raises(ledger.Clash):
        ledger.rotate(db, [(asha, (x,), (y,)), (ravi, (y,), (x,))])

    assert held_offering(db, asha) == x
    assert meetings(db, asha) == A1
    assert meetings(db, ravi) == before
    assert (seats(db, x), seats(db, y)) == (1, 1)


def test_rotate_nothing(db, ring):
    (x, y, z), (asha, ravi, meera) = ring

    ledger.rotate(db, [])

    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]


# ---------- units of two offerings ----------
# To the ledger a unit is just a group of offerings; here each is a "theory" and a "lab" in another course.


def holdings(db, student_id):
    """The student's registrations as {offering_id: registration_id}."""
    return dict(
        db.execute(
            "SELECT offering_id, id FROM registrations WHERE student_id = %s", (student_id,)
        ).fetchall()
    )


@pytest.fixture
def theory_and_lab(db, course_id):
    """A one-seat theory class (A1) and a one-seat lab (L7+L8, Tue 08:00-09:40), both empty."""
    theory = add_offering(db, course_id)
    lab = add_offering(db, add_course(db, "LAB101"), slot_code="L7+L8")
    return theory, lab


def test_place_unit_takes_both_seats(db, student_id, theory_and_lab):
    theory, lab = theory_and_lab

    placed = ledger.place(db, student_id, (theory, lab))

    assert [p.offering_id for p in placed] == [theory, lab]
    assert holdings(db, student_id) == {p.offering_id: p.registration_id for p in placed}
    assert (seats(db, theory), seats(db, lab)) == (1, 1)
    assert meetings(db, student_id) == [(480, 530), (1920, 1970), (1970, 2020), (3415, 3465)]


def test_place_returns_placements_in_the_order_of_the_unit(db, student_id, theory_and_lab):
    """Seats are taken lowest id first, whatever order the unit is in."""
    theory, lab = theory_and_lab

    placed = ledger.place(db, student_id, (lab, theory))

    assert [p.offering_id for p in placed] == [lab, theory]


def test_place_unit_with_full_lab_takes_nothing(db, student_id, theory_and_lab):
    theory, lab = theory_and_lab
    ledger.place(db, add_student(db, "RAVI"), (lab,))

    with pytest.raises(ledger.OfferingFull, match=f"Offering {lab} is full"):
        ledger.place(db, student_id, (theory, lab))

    assert seats(db, theory) == 0
    assert holdings(db, student_id) == {}


def test_place_unit_with_clashing_lab_takes_nothing(db, student_id, theory_and_lab):
    theory, lab = theory_and_lab
    other = add_offering(db, add_course(db, "MAT101"), slot_code="B1")  # Tue 08:00, like the lab
    ledger.place(db, student_id, (other,))

    with pytest.raises(ledger.Clash):
        ledger.place(db, student_id, (theory, lab))

    assert (seats(db, theory), seats(db, lab)) == (0, 0)
    assert set(holdings(db, student_id)) == {other}


def test_remove_unit_gives_both_seats_back(db, student_id, theory_and_lab):
    theory, lab = theory_and_lab
    placed = ledger.place(db, student_id, (theory, lab))

    removed = ledger.remove(db, [p.registration_id for p in placed])

    assert sorted(removed) == sorted([(student_id, theory), (student_id, lab)])
    assert (seats(db, theory), seats(db, lab)) == (0, 0)
    assert holdings(db, student_id) == {}


def test_remove_with_one_unknown_id_removes_nothing(db, student_id, course_id):
    x = add_offering(db, course_id)
    [placed] = ledger.place(db, student_id, (x,))

    with pytest.raises(ledger.RegistrationNotFound):
        ledger.remove(db, [placed.registration_id, 999_999])

    assert set(holdings(db, student_id)) == {x}
    assert seats(db, x) == 1


@pytest.fixture
def unit_and_single(db, theory_and_lab):
    """Asha holds (theory, lab), Ravi holds b (C1), a course with one part. All full."""
    theory, lab = theory_and_lab
    b = add_offering(db, add_course(db, "MAT101"), slot_code="C1")
    asha, ravi = add_student(db, "ASHA"), add_student(db, "RAVI")
    ledger.place(db, asha, (theory, lab))
    ledger.place(db, ravi, (b,))
    return theory, lab, b, asha, ravi


def test_rotate_across_courses(db, unit_and_single):
    theory, lab, b, asha, ravi = unit_and_single
    asha_times, ravi_times = meetings(db, asha), meetings(db, ravi)

    ledger.rotate(db, [(asha, (theory, lab), (b,)), (ravi, (b,), (theory, lab))])

    assert (set(holdings(db, asha)), set(holdings(db, ravi))) == ({b}, {theory, lab})
    assert (meetings(db, asha), meetings(db, ravi)) == (ravi_times, asha_times)
    assert [seats(db, o) for o in (theory, lab, b)] == [1, 1, 1]


def test_rotate_lab_group_only(db, course_id):
    theory = add_offering(db, course_id, capacity=2)
    lab_course = add_course(db, "LAB101")
    l1 = add_offering(db, lab_course, "Dr. P", slot_code="L7+L8")
    l2 = add_offering(db, lab_course, "Dr. S", slot_code="L9+L10")
    asha, ravi = add_student(db, "ASHA"), add_student(db, "RAVI")
    ledger.place(db, asha, (theory, l1))
    ledger.place(db, ravi, (theory, l2))
    before = {s: holdings(db, s)[theory] for s in (asha, ravi)}

    ledger.rotate(db, [(asha, (theory, l1), (theory, l2)), (ravi, (theory, l2), (theory, l1))])

    assert (set(holdings(db, asha)), set(holdings(db, ravi))) == ({theory, l2}, {theory, l1})
    assert {s: holdings(db, s)[theory] for s in (asha, ravi)} == before
    assert [seats(db, o) for o in (theory, l1, l2)] == [2, 1, 1]


def test_rotate_refuses_units_that_leave_a_lab_seat(db, unit_and_single):
    """Ravi would take only the theory class, so the lab seat Asha gives up would be left free."""
    theory, lab, b, asha, ravi = unit_and_single

    with pytest.raises(ValueError, match="unbalanced"):
        ledger.rotate(db, [(asha, (theory, lab), (b,)), (ravi, (b,), (theory,))])

    assert (set(holdings(db, asha)), set(holdings(db, ravi))) == ({theory, lab}, {b})


def test_rotate_into_a_course_already_held_moves_nobody(db, unit_and_single):
    """Asha holds another class of Ravi's course, so she can't take his."""
    theory, lab, b, asha, ravi = unit_and_single
    math = db.execute("SELECT course_id FROM offerings WHERE id = %s", (b,)).fetchone()[0]
    other = add_offering(db, math, "Dr. Iyer", slot_code="E1")
    ledger.place(db, asha, (other,))
    before = holdings(db, asha), holdings(db, ravi), meetings(db, asha), meetings(db, ravi)

    # Ravi's move comes first, so it has really run when Asha's is refused.
    with pytest.raises(ledger.AlreadyInCourse):
        ledger.rotate(db, [(ravi, (b,), (theory, lab)), (asha, (theory, lab), (b,))])

    assert (holdings(db, asha), holdings(db, ravi), meetings(db, asha), meetings(db, ravi)) == before


def test_same_course_move_keeps_the_registration_id(db, two_slots):
    x, y, asha, ravi = two_slots
    before = holdings(db, asha)[x]

    ledger.rotate(db, [(asha, (x,), (y,)), (ravi, (y,), (x,))])

    assert holdings(db, asha) == {y: before}


def test_other_course_move_makes_a_new_registration(db, unit_and_single):
    """A drop that names Ravi's old registration must not find his new class under the same id."""
    theory, lab, b, asha, ravi = unit_and_single
    before = {*holdings(db, asha).values(), *holdings(db, ravi).values()}

    ledger.rotate(db, [(asha, (theory, lab), (b,)), (ravi, (b,), (theory, lab))])

    assert before.isdisjoint({*holdings(db, asha).values(), *holdings(db, ravi).values()})


def test_trade_lock_belongs_to_the_schema(db):
    """Test runs side by side use different schemas, so they must not wait for each other."""

    def key():
        ledger.lock_trades(db)
        return db.execute(
            "SELECT classid, objid FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
        ).fetchall()

    [ours] = key()
    db.execute("CREATE SCHEMA seatswap_test_other")
    db.execute("CREATE TABLE seatswap_test_other.registrations ()")
    db.execute("SET LOCAL search_path TO seatswap_test_other")
    assert len(key()) == 2 and ours in key()
