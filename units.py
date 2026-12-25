"""Theory and lab: which offerings go together as one unit.

A unit is what a student takes, drops or trades as one thing: (theory, lab), or a single (offering,) for
a one-part course. A repeater, who passed one part and failed the other, takes only the failed part, so
their unit is that single offering. The ledger moves units without knowing these rules.

Nothing here changes any data.
"""

import psycopg

import ledger
from cycles import Unit


class UnitError(Exception):
    """The student asked for offerings that don't make a unit. The message is safe to show them."""


def chosen_unit(
    conn: psycopg.Connection, offering_id: int, lab_offering_id: int | None, *, repeating: bool
) -> Unit:
    """The unit a student is asking for, or UnitError if it isn't a complete one.

    Until the transaction ends, the offering's course can't be given a lab course, so the unit stays complete.
    """
    # Students share this lock, so they never wait for each other here; only adding a lab course
    # (FOR UPDATE in create_course) waits for them, or they for it.
    row = conn.execute(
        """
        SELECT c.id, c.theory_course_id IS NOT NULL
        FROM offerings AS o JOIN courses AS c ON c.id = o.course_id
        WHERE o.id = %s
        FOR KEY SHARE OF c
        """,
        (offering_id,),
    ).fetchone()
    if row is None:
        raise ledger.UnknownOffering("Offering does not exist")
    course_id, is_lab = row
    # A separate query, because one query sees the data as it was when it started: if the lock had to
    # wait, a lab course added meanwhile would be missed.
    has_labs = conn.execute(
        "SELECT EXISTS (SELECT FROM courses WHERE theory_course_id = %s)", (course_id,)
    ).fetchone()[0]

    if repeating:
        if lab_offering_id is not None:
            raise UnitError("A repeating student registers for one part only")
        return (offering_id,)
    if is_lab:
        raise UnitError("Choose the theory class first")
    if lab_offering_id is None:
        if has_labs:
            raise UnitError("Choose a lab for this theory class")
        return (offering_id,)

    belongs = conn.execute(
        "SELECT 1 FROM offerings WHERE id = %s AND theory_offering_id = %s",
        (lab_offering_id, offering_id),
    ).fetchone()
    if belongs is None:
        raise UnitError("Lab does not belong to this theory class")
    return (offering_id, lab_offering_id)


def wanted_unit(
    conn: psycopg.Connection, held: Unit, offering_id: int, lab_offering_id: int | None
) -> Unit:
    """The unit asked for by a student who gives up `held`, or UnitError if they can't trade for it."""
    if not is_repeater_unit(conn, held):
        return chosen_unit(conn, offering_id, lab_offering_id, repeating=False)

    # Only another repeater of the same part can take this seat: a full student who took it would leave
    # a lab seat free. So no other trade could ever complete.
    same_part = conn.execute(
        """
        SELECT held.course_id = wanted.course_id FROM offerings AS held, offerings AS wanted
        WHERE held.id = %s AND wanted.id = %s
        """,
        (held[0], offering_id),
    ).fetchone()
    if same_part is None:
        raise ledger.UnknownOffering("Offering does not exist")
    if lab_offering_id is not None or not same_part[0]:
        raise UnitError("A repeating student can only trade for the same part of the same course")
    return (offering_id,)


def held_unit(conn: psycopg.Connection, student_id: int, offering_id: int) -> Unit | None:
    """The whole unit, theory first, that the student holds this offering in. None if they don't hold it."""
    # One query, so a drop at the same moment can't make it see half a unit.
    unit = tuple(
        row[0]
        for row in conn.execute(
            """
            SELECT o.id
            FROM offerings AS named
            JOIN offerings AS o
              ON o.id = named.id
              OR o.theory_offering_id = named.id   -- named is the theory class, o its lab
              OR o.id = named.theory_offering_id   -- named is the lab, o its theory class
            JOIN registrations AS r ON r.offering_id = o.id AND r.student_id = %s
            WHERE named.id = %s
            ORDER BY o.theory_offering_id NULLS FIRST
            """,
            (student_id, offering_id),
        )
    )
    return unit if offering_id in unit else None


def is_repeater_unit(conn: psycopg.Connection, unit: Unit) -> bool:
    """True if the unit is one part of a course that has two."""
    if len(unit) != 1:
        return False
    return conn.execute(
        """
        SELECT EXISTS (
            SELECT FROM offerings AS o
            JOIN courses AS lab ON lab.theory_course_id IS NOT NULL
             AND o.course_id IN (lab.id, lab.theory_course_id)
            WHERE o.id = %s
        )
        """,
        unit,
    ).fetchone()[0]


def holds_other_part(conn: psycopg.Connection, student_id: int, offering_id: int) -> bool:
    """True if the student holds any class of the other part of this offering's course."""
    return conn.execute(
        """
        SELECT EXISTS (
            SELECT FROM offerings AS o
            JOIN courses AS lab ON lab.theory_course_id IS NOT NULL
             AND o.course_id IN (lab.id, lab.theory_course_id)
            JOIN registrations AS r ON r.student_id = %s
             AND r.course_id IN (lab.id, lab.theory_course_id) AND r.course_id <> o.course_id
            WHERE o.id = %s
        )
        """,
        (student_id, offering_id),
    ).fetchone()[0]
