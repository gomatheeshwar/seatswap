"""Concurrency tests: many requests at the same moment, each on its own database connection.

The other tests run one request at a time inside a single rolled-back transaction. That
can't test locking, because locks only matter between *different* connections, and other
connections can't see uncommitted data. So these tests build their own schema, COMMIT the
setup data so every connection can see it, send requests from many threads at once, and
drop the schema afterwards.
"""

import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient

from db import get_connection, load_schema
from main import app, get_db

STUDENTS = 50


def own_connection():
    """Like get_db, but points each request's fresh connection at the concurrency schema."""
    with get_connection() as conn:
        conn.execute("SET search_path TO seatswap_concurrency")
        conn.commit()  # end the transaction SET started; the setting stays for this connection
        yield conn


@pytest.fixture
def committed_db():
    """A real, committed schema every connection can see. Dropped when the test ends."""
    with get_connection() as conn:
        # IF EXISTS: clean up if an earlier run was killed before it could drop the schema.
        conn.execute("DROP SCHEMA IF EXISTS seatswap_concurrency CASCADE")
        conn.execute("CREATE SCHEMA seatswap_concurrency")
        conn.execute("SET search_path TO seatswap_concurrency")
        load_schema(conn)
        conn.commit()
        app.dependency_overrides[get_db] = own_connection
        try:
            yield conn
            conn.rollback()
            assert no_clashes(conn)  # whatever a test raced, no student may end up double-booked
        finally:
            del app.dependency_overrides[get_db]
            conn.rollback()
            conn.execute("DROP SCHEMA seatswap_concurrency CASCADE")
            conn.commit()


def add_offering(db, capacity):
    """Insert a course and one offering of it; return (course_id, offering_id)."""
    course_id = db.execute(
        "INSERT INTO courses (code, title) VALUES ('CS101', 'Python') RETURNING id"
    ).fetchone()[0]
    offering_id = db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, 'Dr. Rao', 'A1', %s)
        RETURNING id
        """,
        (course_id, capacity),
    ).fetchone()[0]
    return course_id, offering_id


def add_students(db, count):
    return [
        db.execute(
            "INSERT INTO students (reg_no, name) VALUES (%s, %s) RETURNING id",
            (f"RACE{n:03}", f"Student {n}"),
        ).fetchone()[0]
        for n in range(count)
    ]


def seats_taken(db, offering_id):
    return db.execute(
        "SELECT seats_taken FROM offerings WHERE id = %s", (offering_id,)
    ).fetchone()[0]


@pytest.mark.parametrize("capacity", [1, 5])
def test_many_students_race_for_limited_seats(committed_db, capacity):
    db = committed_db
    _, offering_id = add_offering(db, capacity)
    student_ids = add_students(db, STUDENTS)
    db.commit()  # make the setup visible to the other connections

    # Every thread waits here until all of them have arrived, then they all go at once.
    start = Barrier(STUDENTS, timeout=30)

    def register(student_id):
        client = TestClient(app)  # one client per thread, so requests really run side by side
        start.wait()
        response = client.post(
            "/registrations", json={"student_id": student_id, "offering_id": offering_id}
        )
        return response.status_code

    with ThreadPoolExecutor(max_workers=STUDENTS) as pool:
        statuses = Counter(pool.map(register, student_ids))

    # Exactly `capacity` students win; everyone else is told the offering is full.
    assert statuses == {201: capacity, 409: STUDENTS - capacity}
    assert seats_taken(db, offering_id) == capacity
    assert db.execute("SELECT count(*) FROM registrations").fetchone()[0] == capacity


DROPPERS = 20


def wait_until_blocked(db, count, timeout=30):
    """Wait until `count` connections are stuck waiting for a row lock."""
    deadline = time.monotonic() + timeout
    while True:
        waiting = db.execute(
            """
            SELECT count(*) FROM pg_stat_activity
            WHERE datname = current_database() AND wait_event_type = 'Lock'
            """
        ).fetchone()[0]
        db.rollback()  # pg_stat_activity is frozen within a transaction; start fresh each time
        if waiting >= count:
            return
        if time.monotonic() > deadline:
            raise TimeoutError(f"only {waiting} of {count} requests reached the lock")
        time.sleep(0.05)


@pytest.mark.parametrize("other_students", [0, 3])
def test_simultaneous_drops_of_one_registration(committed_db, other_students):
    """Many requests drop the same registration at once: one succeeds, the rest get 404.

    With other_students=0 the offering's last seat is the one being dropped, which is the
    case where a wrong design would push seats_taken below 0.
    """
    db = committed_db
    course_id, offering_id = add_offering(db, capacity=10)
    target, *others = [
        db.execute(
            """
            INSERT INTO registrations (student_id, course_id, offering_id)
            VALUES (%s, %s, %s)
            RETURNING id
            """,
            (student_id, course_id, offering_id),
        ).fetchone()[0]
        for student_id in add_students(db, 1 + other_students)
    ]
    db.execute(
        "UPDATE offerings SET seats_taken = %s WHERE id = %s",
        (1 + other_students, offering_id),
    )
    db.commit()

    def drop(_):
        # A server error comes back as a 500 status we can count, instead of an exception.
        client = TestClient(app, raise_server_exceptions=False)
        return client.delete(f"/registrations/{target}").status_code

    # A plain race almost never lines up: one drop finishes in milliseconds, long before
    # the others have even connected. So force the worst timing. This connection holds
    # the offering's row lock, every drop reads the registration and then queues up
    # behind the lock, and only then is the lock released.
    with get_connection() as blocker:
        blocker.execute(
            "SELECT 1 FROM seatswap_concurrency.offerings WHERE id = %s FOR UPDATE",
            (offering_id,),
        )
        with ThreadPoolExecutor(max_workers=DROPPERS) as pool:
            results = pool.map(drop, range(DROPPERS))
            wait_until_blocked(db, DROPPERS)
            blocker.commit()  # release the lock: the queued drops now run one at a time
            statuses = Counter(results)

    assert statuses == {204: 1, 404: DROPPERS - 1}
    assert seats_taken(db, offering_id) == other_students
    assert db.execute("SELECT count(*) FROM registrations").fetchone()[0] == other_students


def test_registers_racing_a_drop_of_the_last_seat(committed_db):
    """A full one-seat offering: its student drops while 20 others try to register.

    All 21 requests are released at once. Registers that run before the drop find it full; at
    most one after it gets the freed seat. Whatever the order, the count must match.

    (Holding the row lock to force the timing, as the drop test does, doesn't work here: a
    register into a full offering doesn't wait for the lock, its UPDATE just matches no row.)
    """
    db = committed_db
    course_id, offering_id = add_offering(db, capacity=1)
    holder, *others = add_students(db, 1 + 20)
    registration = db.execute(
        """
        INSERT INTO registrations (student_id, course_id, offering_id)
        VALUES (%s, %s, %s)
        RETURNING id
        """,
        (holder, course_id, offering_id),
    ).fetchone()[0]
    db.execute("UPDATE offerings SET seats_taken = 1 WHERE id = %s", (offering_id,))
    db.commit()

    drop, *registers = send_together(
        [("DELETE", f"/registrations/{registration}", None)]
        + [
            ("POST", "/registrations", {"student_id": s, "offering_id": offering_id})
            for s in others
        ]
    )

    assert drop.status_code == 204
    statuses = Counter(r.status_code for r in registers)
    assert set(statuses) <= {201, 409}
    assert statuses[201] <= 1
    assert seats_taken(db, offering_id) == statuses[201]
    assert db.execute("SELECT count(*) FROM registrations").fetchone()[0] == statuses[201]


# ---------- swaps ----------


def send_together(requests):
    """Send each (method, url, body) from its own thread, all released at the same moment."""
    start = Barrier(len(requests), timeout=30)

    def send(request):
        method, url, body = request
        client = TestClient(app, raise_server_exceptions=False)
        start.wait()
        return client.request(method, url, json=body)

    with ThreadPoolExecutor(max_workers=len(requests)) as pool:
        return list(pool.map(send, requests))


def add_sections(db, capacity, count):
    """One course with `count` offerings of it; return their ids, lowest first."""
    course_id = db.execute(
        "INSERT INTO courses (code, title) VALUES ('CS102', 'Data Structures') RETURNING id"
    ).fetchone()[0]
    return [
        db.execute(
            """
            INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
            VALUES (%s, %s, 'B1', %s)
            RETURNING id
            """,
            (course_id, f"Dr. {n}", capacity),
        ).fetchone()[0]
        for n in range(count)
    ]


def swap_body(student_id, from_id, to_id, key):
    return {
        "student_id": student_id,
        "from_offering_id": from_id,
        "to_offering_id": to_id,
        "idempotency_key": key,
    }


def register_all(students, offering_id):
    setup = TestClient(app)
    for student_id in students:
        response = setup.post(
            "/registrations", json={"student_id": student_id, "offering_id": offering_id}
        )
        assert response.status_code == 201


def held_offering(db, student_id):
    return db.execute(
        "SELECT offering_id FROM registrations WHERE student_id = %s", (student_id,)
    ).fetchone()[0]


def test_outsiders_cannot_take_a_seat_during_a_swap(committed_db):
    """The project's main promise: two full offerings swap while 20 others try to get in."""
    db = committed_db
    x, y = add_sections(db, capacity=1, count=2)
    asha, ravi, *outsiders = add_students(db, 2 + 20)
    db.commit()
    register_all([asha], x)
    register_all([ravi], y)
    pending = TestClient(app).post("/swap-requests", json=swap_body(asha, x, y, "asha"))
    assert pending.json()["status"] == "pending"

    # Ravi completes the swap while half the outsiders try for x and half for y.
    swap, *outsider_responses = send_together(
        [("POST", "/swap-requests", swap_body(ravi, y, x, "ravi"))]
        + [
            ("POST", "/registrations", {"student_id": s, "offering_id": x if n % 2 else y})
            for n, s in enumerate(outsiders)
        ]
    )

    assert swap.status_code == 201
    assert swap.json()["status"] == "executed"
    assert Counter(r.status_code for r in outsider_responses) == {409: 20}
    assert (held_offering(db, asha), held_offering(db, ravi)) == (y, x)
    assert (seats_taken(db, x), seats_taken(db, y)) == (1, 1)
    assert db.execute("SELECT count(*) FROM registrations").fetchone()[0] == 2


def test_opposite_requests_never_miss_each_other(committed_db):
    """10 students go x->y and 10 go y->x, all at once: every request must end up executed."""
    db = committed_db
    x, y = add_sections(db, capacity=10, count=2)
    students = add_students(db, 20)
    db.commit()
    in_x, in_y = students[:10], students[10:]
    register_all(in_x, x)
    register_all(in_y, y)

    responses = send_together(
        [("POST", "/swap-requests", swap_body(s, x, y, f"key-{s}")) for s in in_x]
        + [("POST", "/swap-requests", swap_body(s, y, x, f"key-{s}")) for s in in_y]
    )

    assert Counter(r.status_code for r in responses) == {201: 20}
    # A response may say "pending" if a later request matched it, so check the final state.
    statuses = db.execute("SELECT status, count(*) FROM swap_requests GROUP BY status").fetchall()
    assert statuses == [("executed", 20)]
    assert all(held_offering(db, s) == y for s in in_x)
    assert all(held_offering(db, s) == x for s in in_y)
    assert (seats_taken(db, x), seats_taken(db, y)) == (10, 10)


def test_simultaneous_retries_apply_the_swap_once(committed_db):
    """The same request sent 20 times at once: one swap, and every copy gets the same answer."""
    db = committed_db
    x, y = add_sections(db, capacity=1, count=2)
    asha, ravi = add_students(db, 2)
    db.commit()
    register_all([asha], x)
    register_all([ravi], y)
    TestClient(app).post("/swap-requests", json=swap_body(ravi, y, x, "ravi"))

    responses = send_together([("POST", "/swap-requests", swap_body(asha, x, y, "asha"))] * 20)

    assert Counter(r.status_code for r in responses) == {201: 1, 200: 19}
    assert {r.json()["status"] for r in responses} == {"executed"}
    assert len({r.json()["id"] for r in responses}) == 1
    assert (held_offering(db, asha), held_offering(db, ravi)) == (y, x)
    assert db.execute("SELECT count(*) FROM swap_requests").fetchone()[0] == 2


def test_cancels_racing_the_requests_that_would_match_them(committed_db):
    """10 students in x have pending x->y requests. All at once, each cancels while someone in
    y asks y->x. For every request, either the cancel wins (nobody moves) or the swap wins (the
    cancel gets 409): never a request reported cancelled whose student was moved anyway.
    """
    db = committed_db
    x, y = add_sections(db, capacity=10, count=2)
    students = add_students(db, 20)
    db.commit()
    in_x, in_y = students[:10], students[10:]
    register_all(in_x, x)
    register_all(in_y, y)
    setup = TestClient(app)
    request_of = {
        s: setup.post("/swap-requests", json=swap_body(s, x, y, f"x-{s}")).json()["id"]
        for s in in_x
    }

    responses = send_together(
        [("POST", f"/swap-requests/{request_of[s]}/cancel", None) for s in in_x]
        + [("POST", "/swap-requests", swap_body(s, y, x, f"y-{s}")) for s in in_y]
    )
    cancels, swaps = responses[:10], responses[10:]

    assert Counter(r.status_code for r in swaps) == {201: 10}
    for student, response in zip(in_x, cancels):
        if response.status_code == 200:  # cancel won: the student stayed
            assert held_offering(db, student) == x
        else:  # the swap won: the student moved and the request stays executed
            assert response.status_code == 409
            assert held_offering(db, student) == y
    moved_out_of_x = sum(held_offering(db, s) == y for s in in_x)
    moved_out_of_y = sum(held_offering(db, s) == x for s in in_y)
    assert moved_out_of_x == moved_out_of_y
    assert (seats_taken(db, x), seats_taken(db, y)) == (10, 10)
    assert counts_match(db)


# ---------- multi-party swaps ----------


def counts_match(db):
    """True if every offering's seats_taken equals the number of students actually in it."""
    wrong = db.execute(
        """
        SELECT o.id FROM offerings AS o
        LEFT JOIN registrations AS r ON r.offering_id = o.id
        GROUP BY o.id
        HAVING o.seats_taken <> count(r.id)
        """
    ).fetchall()
    return wrong == []


def test_many_three_way_cycles_close_at_once(committed_db):
    """10 students in each of x, y, z ask x->y, y->z, z->x, all 30 at the same moment.

    There are no opposite requests, so only three-way cycles can execute. Every request
    must end up executed: none missed, none used twice.
    """
    db = committed_db
    x, y, z = add_sections(db, capacity=10, count=3)
    students = add_students(db, 30)
    db.commit()
    in_x, in_y, in_z = students[:10], students[10:20], students[20:]
    register_all(in_x, x)
    register_all(in_y, y)
    register_all(in_z, z)

    responses = send_together(
        [("POST", "/swap-requests", swap_body(s, x, y, f"key-{s}")) for s in in_x]
        + [("POST", "/swap-requests", swap_body(s, y, z, f"key-{s}")) for s in in_y]
        + [("POST", "/swap-requests", swap_body(s, z, x, f"key-{s}")) for s in in_z]
    )

    assert Counter(r.status_code for r in responses) == {201: 30}
    statuses = db.execute("SELECT status, count(*) FROM swap_requests GROUP BY status").fetchall()
    assert statuses == [("executed", 30)]
    assert all(held_offering(db, s) == y for s in in_x)
    assert all(held_offering(db, s) == z for s in in_y)
    assert all(held_offering(db, s) == x for s in in_z)
    assert (seats_taken(db, x), seats_taken(db, y), seats_taken(db, z)) == (10, 10, 10)


def test_outsiders_cannot_take_a_seat_during_a_three_way_swap(committed_db):
    db = committed_db
    x, y, z = add_sections(db, capacity=1, count=3)
    asha, ravi, meera, *outsiders = add_students(db, 3 + 30)
    db.commit()
    for student, offering in ((asha, x), (ravi, y), (meera, z)):
        register_all([student], offering)
    setup = TestClient(app)
    assert setup.post("/swap-requests", json=swap_body(asha, x, y, "asha")).status_code == 201
    assert setup.post("/swap-requests", json=swap_body(ravi, y, z, "ravi")).status_code == 201

    # Meera closes the cycle while 10 outsiders try for each of x, y and z.
    swap, *outsider_responses = send_together(
        [("POST", "/swap-requests", swap_body(meera, z, x, "meera"))]
        + [
            ("POST", "/registrations", {"student_id": s, "offering_id": (x, y, z)[n % 3]})
            for n, s in enumerate(outsiders)
        ]
    )

    assert swap.status_code == 201
    assert swap.json()["status"] == "executed"
    assert Counter(r.status_code for r in outsider_responses) == {409: 30}
    assert [held_offering(db, s) for s in (asha, ravi, meera)] == [y, z, x]
    assert (seats_taken(db, x), seats_taken(db, y), seats_taken(db, z)) == (1, 1, 1)
    assert counts_match(db)


def test_drop_waiting_while_a_swap_moves_the_registration(committed_db):
    """Ravi drops his seat in y while a swap is moving him from y to z.

    The timing is forced: a blocker holds the row of z, so the swap, which already has the trade lock,
    waits when it points Ravi's registration at z. Ravi's drop arrives and waits for the trade lock.
    Then the blocker lets go: the swap moves Ravi to z and commits, and only then does the drop run.
    The seat must come back to z, where Ravi actually was, not to y.
    """
    db = committed_db
    x, y, z = add_sections(db, capacity=1, count=3)
    asha, ravi, meera = add_students(db, 3)
    db.commit()
    for student, offering in ((asha, x), (ravi, y), (meera, z)):
        register_all([student], offering)
    setup = TestClient(app)
    setup.post("/swap-requests", json=swap_body(asha, x, y, "asha"))
    setup.post("/swap-requests", json=swap_body(ravi, y, z, "ravi"))
    ravi_registration = db.execute(
        "SELECT id FROM registrations WHERE student_id = %s", (ravi,)
    ).fetchone()[0]

    with get_connection() as blocker, ThreadPoolExecutor(max_workers=2) as pool:
        blocker.execute(
            "SELECT 1 FROM seatswap_concurrency.offerings WHERE id = %s FOR UPDATE", (z,)
        )
        swap = pool.submit(
            TestClient(app, raise_server_exceptions=False).post,
            "/swap-requests",
            json=swap_body(meera, z, x, "meera"),
        )
        wait_until_blocked(db, 1)  # the swap has the trade lock, and waits for z
        drop = pool.submit(
            TestClient(app, raise_server_exceptions=False).delete,
            f"/registrations/{ravi_registration}",
        )
        wait_until_blocked(db, 2)  # the drop waits for the trade lock
        blocker.commit()  # let the swap finish; the drop runs after it

        assert swap.result().json()["status"] == "executed"
        assert drop.result().status_code == 204

    assert [held_offering(db, s) for s in (asha, meera)] == [y, x]
    assert db.execute(
        "SELECT count(*) FROM registrations WHERE student_id = %s", (ravi,)
    ).fetchone()[0] == 0
    assert (seats_taken(db, x), seats_taken(db, y), seats_taken(db, z)) == (1, 1, 0)
    assert counts_match(db)


# ---------- timetable clashes ----------


def no_clashes(db):
    """True if no student holds two classes that overlap, worked out from the offerings' slots.

    It doesn't trust registration_meetings, so it also catches saved times that are out of step.
    """
    overlapping = db.execute(
        """
        SELECT a.student_id FROM registrations AS a
        JOIN registrations AS b ON b.student_id = a.student_id AND b.id > a.id
        JOIN offering_meetings AS am ON am.offering_id = a.offering_id
        JOIN offering_meetings AS bm ON bm.offering_id = b.offering_id
        WHERE am.minutes && bm.minutes
        """
    ).fetchall()
    return overlapping == []


def add_slot_offering(db, code, slot_code, capacity=1, faculty_name="Dr. Rao"):
    """An offering in the given slot, creating its course if needed."""
    course_id = db.execute(
        """
        INSERT INTO courses (code, title) VALUES (%s, %s)
        ON CONFLICT (code) DO UPDATE SET title = excluded.title RETURNING id
        """,
        (code, code),
    ).fetchone()[0]
    return db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, %s, %s, %s) RETURNING id
        """,
        (course_id, faculty_name, slot_code, capacity),
    ).fetchone()[0]


@pytest.mark.parametrize("attempt", range(3))
def test_one_student_registers_ten_clashing_courses_at_once(committed_db, attempt):
    """Ten different courses, so no seat lock is shared: only the timetable can refuse."""
    db = committed_db
    slots = ["A1", "L1+L2"] * 5  # both cover Mon 08:00
    offerings = [add_slot_offering(db, f"C{n}", slot) for n, slot in enumerate(slots)]
    [asha] = add_students(db, 1)
    db.commit()

    responses = send_together(
        [("POST", "/registrations", {"student_id": asha, "offering_id": o}) for o in offerings]
    )

    assert Counter(r.status_code for r in responses) == {201: 1, 409: 9}
    assert sum(seats_taken(db, o) for o in offerings) == 1
    assert counts_match(db)
    assert no_clashes(db)


def lock_student(conn, student_id, wait=True):
    """Lock the student's row as the ledger does. With wait=False, return False if it is taken."""
    return conn.execute(
        "SELECT 1 FROM seatswap_concurrency.students WHERE id = %s FOR NO KEY UPDATE"
        + ("" if wait else " SKIP LOCKED"),
        (student_id,),
    ).fetchone() is not None


def test_registers_of_one_student_queue_up(committed_db):
    """Clashing registers must wait for each other on the student's row, not on the constraint.

    PostgreSQL inserts a row and only then checks the exclusion constraint, so two inserts at the
    same moment can each find the other and wait for it: a deadlock, and a 500 for one of them.
    That happens in about 1 race in 100, so this test checks the queue that prevents it instead.
    """
    db = committed_db
    offerings = [add_slot_offering(db, f"C{n}", "A1") for n in range(5)]
    [asha] = add_students(db, 1)
    db.commit()

    def register(offering_id):
        client = TestClient(app, raise_server_exceptions=False)
        body = {"student_id": asha, "offering_id": offering_id}
        return client.post("/registrations", json=body).status_code

    with ThreadPoolExecutor(max_workers=5) as pool, get_connection() as blocker:
        lock_student(blocker, asha)
        results = pool.map(register, offerings)
        wait_until_blocked(db, 5, timeout=10)
        blocker.commit()
        assert Counter(results) == {201: 1, 409: 4}
    assert no_clashes(db)


def test_swap_locks_its_students_lowest_id_first(committed_db):
    """If everyone who locks several students takes them in the same order, nobody can hold a student
    another needs while waiting for one they hold.

    Here a blocker holds the lower id, and the swap is closed by the higher one, so a swap that
    locked students in cycle order would already be holding the higher id while it waits.
    """
    db = committed_db
    x, y = add_sections(db, capacity=1, count=2)
    asha, ravi = add_students(db, 2)  # asha has the lower id
    db.commit()
    register_all([asha], x)
    register_all([ravi], y)
    TestClient(app).post("/swap-requests", json=swap_body(asha, x, y, "asha"))

    with (
        ThreadPoolExecutor(max_workers=1) as pool,
        get_connection() as blocker,
        get_connection() as other,
    ):
        lock_student(blocker, asha)
        swap = pool.submit(
            TestClient(app, raise_server_exceptions=False).post,
            "/swap-requests",
            json=swap_body(ravi, y, x, "ravi"),
        )
        wait_until_blocked(db, 1, timeout=10)
        ravi_is_free = lock_student(other, ravi, wait=False)
        other.rollback()
        blocker.commit()
        assert swap.result().json()["status"] == "executed"
    assert ravi_is_free


def test_swaps_racing_registrations_that_clash_with_them(committed_db):
    """10 students each ask for a swap that would execute, and register a lab over the slot they
    would get, all at once. Each ends up with the swap or the lab, never both and never neither.
    """
    db = committed_db
    x = add_slot_offering(db, "CS102", "A1", capacity=10, faculty_name="Dr. X")
    y = add_slot_offering(db, "CS102", "B1", capacity=10, faculty_name="Dr. Y")
    lab = add_slot_offering(db, "PHY101", "L7+L8", capacity=10)  # overlaps B1, not A1
    students = add_students(db, 20)
    db.commit()
    in_x, in_y = students[:10], students[10:]
    register_all(in_x, x)
    register_all(in_y, y)
    setup = TestClient(app)
    for s in in_y:
        assert setup.post("/swap-requests", json=swap_body(s, y, x, f"y-{s}")).status_code == 201

    responses = send_together(
        [("POST", "/swap-requests", swap_body(s, x, y, f"x-{s}")) for s in in_x]
        + [("POST", "/registrations", {"student_id": s, "offering_id": lab}) for s in in_x]
    )
    swaps, labs = responses[:10], responses[10:]

    assert {r.status_code for r in responses} <= {201, 409}
    for swap, registered in zip(swaps, labs):
        swapped = swap.status_code == 201 and swap.json()["status"] == "executed"
        assert swapped != (registered.status_code == 201)
    assert counts_match(db)
    assert no_clashes(db)
