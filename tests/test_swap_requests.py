import psycopg
import pytest

import ledger
import main


def add_offering(db, course_id, faculty_name, capacity=60, slot_code="A1"):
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
    assert retry.json() == {**first.json(), "status": "cancelled"}  # the drop cancelled it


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


# ---------- matching and executing swaps ----------


def add_student(db, reg_no):
    return db.execute(
        "INSERT INTO students (reg_no, name) VALUES (%s, %s) RETURNING id", (reg_no, reg_no)
    ).fetchone()[0]


def held_offering(db, student_id):
    return db.execute(
        "SELECT offering_id FROM registrations WHERE student_id = %s", (student_id,)
    ).fetchone()[0]


def seats(db, offering_id):
    return db.execute(
        "SELECT seats_taken FROM offerings WHERE id = %s", (offering_id,)
    ).fetchone()[0]


def status_of(client, request_id):
    return client.get(f"/swap-requests/{request_id}").json()["status"]


def remove_registration_directly(db, student_id):
    """Take the student out of their offering without the drop endpoint.

    ledger.remove gives the seat back but, unlike a drop, leaves the student's pending requests
    alone. That is the way to leave a request stale: the case the expiry step in swap execution
    guards against.
    """
    registration_id = db.execute(
        "SELECT id FROM registrations WHERE student_id = %s", (student_id,)
    ).fetchone()[0]
    ledger.remove(db, [registration_id])


@pytest.fixture
def full_pair(client, db, course_id):
    """Offerings x and y with one seat each, both full: Asha holds x, Ravi holds y."""
    x = add_offering(db, course_id, "Dr. Rao", capacity=1)
    y = add_offering(db, course_id, "Dr. Iyer", capacity=1)
    asha = add_student(db, "ASHA")
    ravi = add_student(db, "RAVI")
    register(client, asha, x)
    register(client, ravi, y)
    return x, y, asha, ravi


def test_opposite_requests_swap_even_when_both_offerings_are_full(client, db, full_pair):
    x, y, asha, ravi = full_pair
    first = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1")).json()
    assert first["status"] == "pending"

    second = client.post("/swap-requests", json=swap_body(ravi, y, x, key="ravi-1"))

    assert second.status_code == 201
    assert second.json()["status"] == "executed"
    assert status_of(client, first["id"]) == "executed"
    assert held_offering(db, asha) == y
    assert held_offering(db, ravi) == x
    assert (seats(db, x), seats(db, y)) == (1, 1)  # no seat was ever freed


def test_requests_in_the_same_direction_do_not_match(client, db, full_pair):
    x, y, asha, _ = full_pair
    meera = add_student(db, "MEERA")
    db.execute("UPDATE offerings SET capacity = 2 WHERE id = %s", (x,))
    register(client, meera, x)

    client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1"))
    response = client.post("/swap-requests", json=swap_body(meera, x, y, key="meera-1"))

    assert response.json()["status"] == "pending"
    assert held_offering(db, asha) == x
    assert held_offering(db, meera) == x


def test_oldest_pending_request_is_matched_first(client, db, full_pair):
    x, y, asha, ravi = full_pair
    meera = add_student(db, "MEERA")
    db.execute("UPDATE offerings SET capacity = 2 WHERE id = %s", (x,))
    register(client, meera, x)
    asha_request = client.post("/swap-requests", json=swap_body(asha, x, y, key="a")).json()
    meera_request = client.post("/swap-requests", json=swap_body(meera, x, y, key="m")).json()

    client.post("/swap-requests", json=swap_body(ravi, y, x, key="r"))

    assert status_of(client, asha_request["id"]) == "executed"
    assert status_of(client, meera_request["id"]) == "pending"
    assert held_offering(db, asha) == y
    assert held_offering(db, meera) == x


def test_stale_request_is_expired_and_skipped(client, db, full_pair):
    x, y, asha, ravi = full_pair
    meera = add_student(db, "MEERA")
    db.execute("UPDATE offerings SET capacity = 2 WHERE id = %s", (x,))
    register(client, meera, x)
    asha_request = client.post("/swap-requests", json=swap_body(asha, x, y, key="a")).json()
    meera_request = client.post("/swap-requests", json=swap_body(meera, x, y, key="m")).json()
    remove_registration_directly(db, asha)

    response = client.post("/swap-requests", json=swap_body(ravi, y, x, key="r"))

    assert response.json()["status"] == "executed"
    assert status_of(client, asha_request["id"]) == "expired"
    assert status_of(client, meera_request["id"]) == "executed"
    assert held_offering(db, meera) == y
    assert held_offering(db, ravi) == x


def test_retry_after_execution_returns_executed_request(client, db, full_pair):
    x, y, asha, ravi = full_pair
    client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1"))
    client.post("/swap-requests", json=swap_body(ravi, y, x, key="ravi-1"))

    retry = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1"))

    assert retry.status_code == 200
    assert retry.json()["status"] == "executed"
    assert held_offering(db, asha) == y  # the retry did not swap anyone back
    assert held_offering(db, ravi) == x


# ---------- multi-party swaps (cycles) ----------


def full_ring(client, db, course_id, size):
    """`size` full offerings with one seat each, and one student holding each of them."""
    offerings = [add_offering(db, course_id, f"Dr. {n}", capacity=1) for n in range(size)]
    students = [add_student(db, f"RING{n}") for n in range(size)]
    for student, offering in zip(students, offerings):
        register(client, student, offering)
    return offerings, students


def ask_round_the_ring(client, offerings, students):
    """Each student asks for the next offering; the last one asks for the first."""
    responses = []
    for n, student in enumerate(students):
        want = offerings[(n + 1) % len(offerings)]
        body = swap_body(student, offerings[n], want, key=f"ring-{n}")
        responses.append(client.post("/swap-requests", json=body))
    return responses


def test_three_way_swap_between_full_offerings(client, db, course_id):
    (x, y, z), (asha, ravi, meera) = full_ring(client, db, course_id, 3)

    first, second, last = ask_round_the_ring(client, [x, y, z], [asha, ravi, meera])

    # No two-way match exists, so the first two wait; the third closes the cycle.
    assert first.json()["status"] == "pending"
    assert second.json()["status"] == "pending"
    assert last.status_code == 201
    assert last.json()["status"] == "executed"
    assert status_of(client, first.json()["id"]) == "executed"
    assert status_of(client, second.json()["id"]) == "executed"
    assert held_offering(db, asha) == y
    assert held_offering(db, ravi) == z
    assert held_offering(db, meera) == x
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)  # no seat was ever freed


@pytest.mark.parametrize(("size", "expected"), [(5, "executed"), (6, "pending")])
def test_longest_allowed_cycle(client, db, course_id, size, expected):
    offerings, students = full_ring(client, db, course_id, size)

    responses = ask_round_the_ring(client, offerings, students)

    assert responses[-1].json()["status"] == expected
    moved = [held_offering(db, s) != o for s, o in zip(students, offerings)]
    assert moved == [expected == "executed"] * size  # everyone moves, or nobody does


def test_failure_mid_swap_rolls_everyone_back(client, db, course_id, monkeypatch):
    """If the second of three moves fails, the first move is undone too: all move or none do."""
    (x, y, z), (asha, ravi, meera) = full_ring(client, db, course_id, 3)
    first = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha")).json()
    second = client.post("/swap-requests", json=swap_body(ravi, y, z, key="ravi")).json()

    real_move = ledger._move
    moves = []

    def fail_on_second_move(conn, student_id, from_id, to_id):
        moves.append(student_id)
        if len(moves) == 2:
            raise RuntimeError("simulated crash in the middle of the swap")
        real_move(conn, student_id, from_id, to_id)

    monkeypatch.setattr(ledger, "_move", fail_on_second_move)

    with pytest.raises(RuntimeError, match="simulated crash"):
        client.post("/swap-requests", json=swap_body(meera, z, x, key="meera"))

    assert len(moves) == 2  # one student really moved before the crash
    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [x, y, z]
    assert (seats(db, x), seats(db, y), seats(db, z)) == (1, 1, 1)
    assert status_of(client, first["id"]) == "pending"
    assert status_of(client, second["id"]) == "pending"
    assert request_count(db) == 2  # Meera's request was not saved either


def test_stale_request_is_expired_and_never_used_in_a_cycle(client, db, course_id):
    (x, y, z), (asha, ravi, meera) = full_ring(client, db, course_id, 3)
    kiran = add_student(db, "KIRAN")
    client.post("/swap-requests", json=swap_body(asha, x, y, key="asha"))
    ravi_request = client.post("/swap-requests", json=swap_body(ravi, y, z, key="ravi")).json()
    # Ravi leaves y, so his request can never run. Kiran takes the freed seat and asks the same.
    remove_registration_directly(db, ravi)
    register(client, kiran, y)
    kiran_request = client.post("/swap-requests", json=swap_body(kiran, y, z, key="kiran")).json()

    # Ravi's request is older than Kiran's, so it would be tried first if it were still pending.
    last = client.post("/swap-requests", json=swap_body(meera, z, x, key="meera"))

    assert last.status_code == 201
    assert last.json()["status"] == "executed"
    assert status_of(client, ravi_request["id"]) == "expired"
    assert status_of(client, kiran_request["id"]) == "executed"
    assert held_offering(db, asha) == y
    assert held_offering(db, kiran) == z
    assert held_offering(db, meera) == x


# ---------- timetable clashes ----------


@pytest.fixture
def two_slots(client, db, course_id):
    """Like full_pair, but in different slots: Asha holds x (A1), Ravi holds y (B1).

    Also returns a lab of another course, on Tue 08:00-09:40, which overlaps B1 but not A1.
    """
    x = add_offering(db, course_id, "Dr. Rao", capacity=1, slot_code="A1")
    y = add_offering(db, course_id, "Dr. Iyer", capacity=1, slot_code="B1")
    lab = add_offering(db, add_course(db, "PHY101"), "Dr. Bose", slot_code="L7+L8")
    asha = add_student(db, "ASHA")
    ravi = add_student(db, "RAVI")
    register(client, asha, x)
    register(client, ravi, y)
    return x, y, lab, asha, ravi


def held_offerings(db, student_id):
    rows = db.execute(
        "SELECT offering_id FROM registrations WHERE student_id = %s", (student_id,)
    ).fetchall()
    return {row[0] for row in rows}


def test_request_for_a_clashing_offering_is_rejected(client, db, two_slots):
    x, y, lab, asha, _ = two_slots
    register(client, asha, lab)

    response = client.post("/swap-requests", json=swap_body(asha, x, y))

    assert response.status_code == 409
    assert response.json() == {"detail": "to_offering clashes with the student's timetable"}
    assert request_count(db) == 0


def test_wanted_offering_may_overlap_the_one_given_up(client, db, student_id, course_id):
    """The student leaves from_offering, so its times don't count against to_offering."""
    x = add_offering(db, course_id, "Dr. Rao", slot_code="A1")
    y = add_offering(db, course_id, "Dr. Iyer", slot_code="L1+L2")  # covers A1's Monday class
    register(client, student_id, x)

    response = client.post("/swap-requests", json=swap_body(student_id, x, y))

    assert response.status_code == 201


def test_swap_between_slots_moves_the_class_times_too(client, db, two_slots):
    x, y, lab, asha, ravi = two_slots
    client.post("/swap-requests", json=swap_body(asha, x, y, key="asha"))

    swap = client.post("/swap-requests", json=swap_body(ravi, y, x, key="ravi"))

    assert swap.json()["status"] == "executed"
    # Asha is now in B1, which the lab overlaps; Ravi has left B1, so the lab is fine for him.
    clash = client.post("/registrations", json={"student_id": asha, "offering_id": lab})
    assert clash.status_code == 409
    register(client, ravi, lab)


def test_request_that_clashes_since_it_was_made_is_expired_and_skipped(
    client, db, course_id, two_slots
):
    """Asha's request is older than Meera's, but Asha has since registered a lab that overlaps y."""
    x, y, lab, asha, ravi = two_slots
    db.execute("UPDATE offerings SET capacity = 2 WHERE id = %s", (x,))
    meera = add_student(db, "MEERA")
    register(client, meera, x)
    asha_request = client.post("/swap-requests", json=swap_body(asha, x, y, key="a")).json()
    meera_request = client.post("/swap-requests", json=swap_body(meera, x, y, key="m")).json()
    register(client, asha, lab)

    response = client.post("/swap-requests", json=swap_body(ravi, y, x, key="r"))

    assert response.json()["status"] == "executed"
    assert status_of(client, asha_request["id"]) == "expired"
    assert status_of(client, meera_request["id"]) == "executed"
    assert held_offerings(db, asha) == {x, lab}
    assert held_offering(db, meera) == y


def test_clash_appearing_just_before_the_moves_leaves_the_request_pending(
    client, db, two_slots, monkeypatch
):
    """Asha registers the lab after the search has picked her request but before anyone moves.

    The database refuses her move, so nobody moves, and Ravi's request is saved as pending.
    """
    x, y, lab, asha, ravi = two_slots
    asha_request = client.post("/swap-requests", json=swap_body(asha, x, y, key="a")).json()
    real_find_cycle = main.find_cycle

    def find_cycle_then_register(*args, **kwargs):
        cycle = real_find_cycle(*args, **kwargs)
        ledger.place(db, asha, (lab,))
        return cycle

    with monkeypatch.context() as patch:
        patch.setattr(main, "find_cycle", find_cycle_then_register)
        response = client.post("/swap-requests", json=swap_body(ravi, y, x, key="r"))

    assert response.status_code == 201
    assert response.json()["status"] == "pending"
    assert status_of(client, response.json()["id"]) == "pending"
    assert status_of(client, asha_request["id"]) == "pending"  # the next search expires it
    assert held_offerings(db, asha) == {x, lab}
    assert held_offerings(db, ravi) == {y}
    assert (seats(db, x), seats(db, y)) == (1, 1)


def test_new_request_that_clashes_before_the_search_is_expired(
    client, db, two_slots, monkeypatch
):
    """Asha registers the lab after her request passed its checks but before the search runs.

    Ravi's request would complete her swap, but hers can't run any more: the answer must say so.
    """
    x, y, lab, asha, ravi = two_slots
    ravi_request = client.post("/swap-requests", json=swap_body(ravi, y, x, key="r")).json()
    real_usable_requests = main.usable_requests

    def register_then_usable_requests(conn, course_id):
        ledger.place(db, asha, (lab,))
        return real_usable_requests(conn, course_id)

    monkeypatch.setattr(main, "usable_requests", register_then_usable_requests)

    response = client.post("/swap-requests", json=swap_body(asha, x, y, key="a"))

    assert response.status_code == 201
    assert response.json()["status"] == "expired"
    assert status_of(client, response.json()["id"]) == "expired"
    assert status_of(client, ravi_request["id"]) == "pending"
    assert held_offerings(db, asha) == {x, lab}


# ---------- cancelling ----------


def cancel(client, request_id):
    return client.post(f"/swap-requests/{request_id}/cancel")


def test_cancel_pending_request(client, full_pair):
    x, y, asha, _ = full_pair
    created = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1")).json()

    response = cancel(client, created["id"])

    assert response.status_code == 200
    assert response.json() == {**created, "status": "cancelled"}
    assert status_of(client, created["id"]) == "cancelled"


def test_cancelled_request_is_never_matched(client, db, full_pair):
    x, y, asha, ravi = full_pair
    created = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1")).json()
    cancel(client, created["id"])

    response = client.post("/swap-requests", json=swap_body(ravi, y, x, key="ravi-1"))

    assert response.json()["status"] == "pending"
    assert held_offering(db, asha) == x
    assert held_offering(db, ravi) == y


def test_cancelling_twice_gives_the_same_answer(client, full_pair):
    x, y, asha, _ = full_pair
    created = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1")).json()

    first = cancel(client, created["id"])
    second = cancel(client, created["id"])

    assert second.status_code == 200
    assert second.json() == first.json()


def test_cannot_cancel_an_executed_request(client, db, full_pair):
    x, y, asha, ravi = full_pair
    created = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1")).json()
    client.post("/swap-requests", json=swap_body(ravi, y, x, key="ravi-1"))

    response = cancel(client, created["id"])

    assert response.status_code == 409
    assert status_of(client, created["id"]) == "executed"
    assert held_offering(db, asha) == y


def test_cancel_unknown_request(client):
    assert cancel(client, 999).status_code == 404


def test_new_request_allowed_after_cancel(client, full_pair):
    x, y, asha, _ = full_pair
    created = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1")).json()
    cancel(client, created["id"])

    response = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-2"))

    assert response.status_code == 201
    assert response.json()["status"] == "pending"


def test_drop_cancels_pending_requests_from_that_offering(client, db, full_pair):
    x, y, asha, _ = full_pair
    created = client.post("/swap-requests", json=swap_body(asha, x, y, key="asha-1")).json()
    registration_id = db.execute(
        "SELECT id FROM registrations WHERE student_id = %s", (asha,)
    ).fetchone()[0]

    assert client.delete(f"/registrations/{registration_id}").status_code == 204

    assert status_of(client, created["id"]) == "cancelled"
