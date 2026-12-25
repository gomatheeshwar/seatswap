"""Fill a throwaway schema with students and classes for a load test, and check the rules afterwards."""

import ledger

# Two popular classes per course: the trader in one wants the other.
SLOTS = ("A1", "B1")


def _course(conn, code):
    return conn.execute(
        "INSERT INTO courses (code, title) VALUES (%s, %s) RETURNING id", (code, f"Course {code}")
    ).fetchone()[0]


def _offering(conn, course_id, slot, capacity):
    return conn.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, %s, %s, %s) RETURNING id
        """,
        (course_id, f"Dr. {slot}", slot, capacity),
    ).fetchone()[0]


def _students(conn, prefix, count):
    return [
        row[0]
        for row in conn.execute(
            """
            INSERT INTO students (reg_no, name)
            SELECT %s || n, 'Student ' || n FROM generate_series(1, %s) AS n RETURNING id
            """,
            (prefix, count),
        )
    ]


def _register(conn, student_id, offering_id):
    return ledger.place(conn, student_id, (offering_id,))[0].registration_id


def _pairs(conn, count, fillers):
    """Pairs of students who want each other's seat, each pair in its own course with two full classes."""
    traders = _students(conn, "TRADER", 2 * count)
    others = _students(conn, "FILLER", 2 * fillers * count)
    pairs = []
    for n in range(count):
        course_id = _course(conn, f"POP{n}")
        pair = []
        for slot in SLOTS:
            offering_id = _offering(conn, course_id, slot, fillers + 1)
            student_id = traders.pop()
            pair.append(
                {
                    "student": student_id,
                    "holds": offering_id,
                    "registration": _register(conn, student_id, offering_id),
                }
            )
            for _ in range(fillers):
                _register(conn, others.pop(), offering_id)
        pairs.append(pair)
    return pairs


def sniper_world(conn, pairs, snipers_per_class=2, fillers=9):
    """Every class is full, and each one has students who keep trying to get in."""
    made = _pairs(conn, pairs, fillers)
    classes = [side["holds"] for pair in made for side in pair]
    snipers = _students(conn, "SNIPER", snipers_per_class * len(classes))
    return {
        "pairs": made,
        "snipers": [
            {"student": student, "wants": classes[n % len(classes)]} for n, student in enumerate(snipers)
        ],
    }


def speed_world(conn, pairs, pending, newcomers):
    """Pairs who trade back and forth, `pending` requests nobody can complete, and students to register."""
    made = _pairs(conn, pairs, fillers=0)

    # They all want one full class that nobody wants to leave, so their requests stay pending.
    course_id = _course(conn, "WAIT")
    held = _offering(conn, course_id, "A1", pending)
    wanted = _offering(conn, course_id, "B1", 0)
    for student_id in _students(conn, "WAITING", pending):
        _register(conn, student_id, held)
        conn.execute(
            """
            INSERT INTO swap_requests (student_id, from_offering_id, to_offering_id, idempotency_key)
            VALUES (%s, %s, %s, %s)
            """,
            (student_id, held, wanted, f"waiting-{student_id}"),
        )

    open_class = _offering(conn, _course(conn, "OPEN"), "C1", newcomers)
    return {"pairs": made, "newcomers": _students(conn, "NEW", newcomers), "open_class": open_class}


def broken_rules(conn):
    """The rules the data breaks now, as sentences. Empty means everything is right."""
    checks = {
        "a class's seats_taken differs from its registrations": """
            SELECT o.id FROM offerings AS o LEFT JOIN registrations AS r ON r.offering_id = o.id
            GROUP BY o.id HAVING o.seats_taken <> count(r.id)
        """,
        "a class has more students than seats": """
            SELECT o.id FROM offerings AS o JOIN registrations AS r ON r.offering_id = o.id
            GROUP BY o.id HAVING count(*) > o.capacity
        """,
        # From the slots, not registration_meetings, so saved times that are out of step show up too.
        "a student has two classes at the same time": """
            SELECT a.student_id FROM registrations AS a
            JOIN registrations AS b ON b.student_id = a.student_id AND b.id > a.id
            JOIN offering_meetings AS am ON am.offering_id = a.offering_id
            JOIN offering_meetings AS bm ON bm.offering_id = b.offering_id
            WHERE am.minutes && bm.minutes
        """,
    }
    return [rule for rule, query in checks.items() if conn.execute(query).fetchone()]


def sniper_result(conn, world):
    """Who holds what at the end, read from the registrations."""
    holds = set(conn.execute("SELECT student_id, offering_id FROM registrations").fetchall())
    traded = without_seat = 0
    for a, b in world["pairs"]:
        traded += (a["student"], b["holds"]) in holds and (b["student"], a["holds"]) in holds
        for side in (a, b):
            without_seat += not any((side["student"], x["holds"]) in holds for x in (a, b))
    sniped = sum((s["student"], s["wants"]) in holds for s in world["snipers"])
    return {"pairs": len(world["pairs"]), "traded": traded, "without_seat": without_seat, "sniped": sniped}
