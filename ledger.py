"""The registration ledger: the only code that writes registrations, their meetings, or seats_taken.

Every change keeps each offering's seats_taken equal to the number of registrations in it. The ledger knows
nothing about HTTP or swap requests, so any booking system could use it. Every function runs inside the
caller's transaction and never commits or rolls back; it uses savepoints only to undo its own partial work.

Students take and give up units: a tuple of offerings that go together, such as (theory, lab). The ledger
does all of a unit or none of it. Which offerings may form a unit is decided by the caller.

Locks are always taken in this order, so no two transactions can each wait for the other:
trade lock, then the wanted course (units.chosen_unit), then offerings (lowest id first), then students
(lowest id first), then registrations.
"""

from collections import Counter
from typing import NamedTuple

import psycopg

from cycles import Unit


class LedgerError(Exception):
    """A refusal a user can cause, such as a full offering. The message is safe to show them."""


class OfferingFull(LedgerError):
    pass


class AlreadyInCourse(LedgerError):
    pass


class UnknownStudent(LedgerError):
    pass


class UnknownOffering(LedgerError):
    pass


class RegistrationNotFound(LedgerError):
    pass


class Clash(LedgerError):
    """The offering's class times overlap a class the student already holds."""


class Placement(NamedTuple):
    registration_id: int
    course_id: int
    offering_id: int


class Removal(NamedTuple):
    student_id: int
    offering_id: int


def lock_trades(conn: psycopg.Connection, *, shared: bool = False) -> None:
    """Take the one trade lock of the whole system. It is released when the transaction ends.

    Exclusive (the default) is for creating or cancelling a trade request: one at a time, so two
    requests that complete each other can't miss each other, and none is used by two circles or
    cancelled while a circle uses it. Shared is for drops: they run side by side, but never during a
    trade, so a trade can't move a registration that is being dropped.

    Take it before any other lock, and never ask for it exclusively after taking it shared: two
    transactions doing that would wait for each other forever.

    It is a PostgreSQL advisory lock: a lock on a number, not on a row. The number is the internal id
    of this schema's registrations table, so test runs in different schemas don't block each other.
    """
    lock = "pg_advisory_xact_lock_shared" if shared else "pg_advisory_xact_lock"
    conn.execute(f"SELECT {lock}('registrations'::regclass::oid::bigint)")


def _lock_students(conn: psycopg.Connection, student_ids: list[int]) -> int:
    """Lock the students' rows, lowest id first, and return how many exist.

    Taken before writing any class times, and always after the offering locks. The exclusion
    constraint alone would keep clashes out, but PostgreSQL inserts a row before checking it, so two
    simultaneous inserts for one student can each wait for the other: a deadlock. With this lock the
    second one waits before inserting, then gets a clean Clash.
    (NO KEY UPDATE, so inserting rows that merely refer to the student doesn't have to wait.)
    """
    return conn.execute(
        "SELECT 1 FROM students WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (student_ids,)
    ).rowcount


def place(conn: psycopg.Connection, student_id: int, unit: Unit) -> list[Placement]:
    """Give the student a seat in every offering of the unit and register them, or change nothing.

    The placements come back in the order of the unit.
    """
    try:
        # Taking the seats and inserting the registrations succeed or fail together.
        with conn.transaction():
            # Lowest id first, so two students taking the same offerings can't deadlock.
            course_of = {
                offering_id: _take_seat(conn, offering_id, alone=len(unit) == 1)
                for offering_id in sorted(unit)
            }
            if _lock_students(conn, [student_id]) == 0:
                raise UnknownStudent("Student does not exist")

            return [
                Placement(
                    _insert_registration(conn, student_id, course_of[offering_id], offering_id),
                    course_of[offering_id],
                    offering_id,
                )
                for offering_id in unit
            ]
    except psycopg.errors.ExclusionViolation:
        raise Clash("Offering clashes with the student's timetable") from None
    except psycopg.errors.UniqueViolation:
        # UNIQUE (student_id, course_id): one offering per course per student.
        raise AlreadyInCourse("Student is already registered for this course") from None


def _take_seat(conn: psycopg.Connection, offering_id: int, *, alone: bool) -> int:
    """Take a seat if one is free, and return the offering's course. `alone`: it is the whole unit."""
    # The UPDATE also locks this offering row, so two requests for the last seat run one after
    # the other, never both.
    seat = conn.execute(
        """
        UPDATE offerings
        SET seats_taken = seats_taken + 1
        WHERE id = %s AND seats_taken < capacity
        RETURNING course_id
        """,
        (offering_id,),
    ).fetchone()
    if seat is not None:
        return seat[0]

    name = "Offering" if alone else f"Offering {offering_id}"  # say which one of a unit it was
    exists = conn.execute("SELECT 1 FROM offerings WHERE id = %s", (offering_id,)).fetchone()
    if exists is None:
        raise UnknownOffering(f"{name} does not exist")
    raise OfferingFull(f"{name} is full")


def _insert_registration(
    conn: psycopg.Connection, student_id: int, course_id: int, offering_id: int
) -> int:
    registration_id = conn.execute(
        """
        INSERT INTO registrations (student_id, course_id, offering_id)
        VALUES (%s, %s, %s)
        RETURNING id
        """,
        (student_id, course_id, offering_id),
    ).fetchone()[0]
    # After the registration, so "already registered for this course" wins over a clash.
    _save_meetings(conn, registration_id, student_id, offering_id)
    return registration_id


def _save_meetings(
    conn: psycopg.Connection, registration_id: int, student_id: int, offering_id: int
) -> None:
    """Copy the offering's class times to the registration.

    The exclusion constraint on registration_meetings refuses times that overlap the student's others.
    """
    conn.execute(
        """
        INSERT INTO registration_meetings (registration_id, student_id, minutes)
        SELECT %s, %s, minutes FROM offering_meetings WHERE offering_id = %s
        """,
        (registration_id, student_id, offering_id),
    )


def remove(conn: psycopg.Connection, registration_ids: list[int]) -> list[Removal]:
    """Delete these registrations and give their seats back, or change nothing if one doesn't exist.

    Takes the shared trade lock, held until the caller's transaction ends, so no trade can move the
    registrations meanwhile, nor use the student's swap requests while the caller cancels them.
    """
    lock_trades(conn, shared=True)
    with conn.transaction():  # the deletes and the seat counts change together
        # Lock the offerings before deleting, in the order everyone locks them.
        conn.execute(
            """
            SELECT 1 FROM offerings
            WHERE id IN (SELECT offering_id FROM registrations WHERE id = ANY(%s))
            ORDER BY id
            FOR NO KEY UPDATE
            """,
            (registration_ids,),
        )
        removed = [
            Removal(*row)
            for row in conn.execute(
                "DELETE FROM registrations WHERE id = ANY(%s) RETURNING student_id, offering_id",
                (registration_ids,),
            )
        ]
        if len(removed) < len(set(registration_ids)):
            raise RegistrationNotFound("Registration does not exist")  # maybe dropped while we waited
        for removal in removed:
            conn.execute(
                "UPDATE offerings SET seats_taken = seats_taken - 1 WHERE id = %s",
                (removal.offering_id,),
            )
    return removed


def rotate(conn: psycopg.Connection, moves: list[tuple[int, Unit, Unit]]) -> None:
    """Move every (student_id, from_unit, to_unit) at once: everyone moves, or nobody does.

    The moves must be balanced: each single offering is given up exactly as often as it is taken, so
    every offering loses as many students as it gains, seats_taken never changes, and no seat is ever
    free for anyone outside the moves to take. That is why full offerings can swap, and why no offering
    needs locking. A swap circle is always balanced; anything else is a bug in the caller and raises
    ValueError before anyone moves.

    Raises, with nobody moved, Clash if a move would give a student two classes at the same time, or
    AlreadyInCourse if it would give them a second class of a course.
    """
    students = [student_id for student_id, _, _ in moves]
    if len(set(students)) != len(students):
        raise ValueError("a student appears in more than one move")
    given_up = Counter(offering_id for _, from_unit, _ in moves for offering_id in from_unit)
    taken = Counter(offering_id for _, _, to_unit in moves for offering_id in to_unit)
    if given_up != taken:
        raise ValueError("unbalanced moves: every offering must lose as many students as it gains")
    if not moves:
        return

    lock_trades(conn)
    try:
        with conn.transaction():  # all the moves, or none of them
            _lock_students(conn, students)
            for student_id, from_unit, to_unit in moves:
                _move(conn, student_id, from_unit, to_unit)
    except psycopg.errors.ExclusionViolation:
        raise Clash("A move clashes with a student's timetable") from None
    except psycopg.errors.UniqueViolation:
        raise AlreadyInCourse("A move takes a student into a course they already hold") from None


def _move(conn: psycopg.Connection, student_id: int, from_unit: Unit, to_unit: Unit) -> None:
    held = dict(  # course -> the registration to give up
        conn.execute(
            "SELECT course_id, id FROM registrations WHERE student_id = %s AND offering_id = ANY(%s)",
            (student_id, list(from_unit)),
        ).fetchall()
    )
    if len(held) != len(from_unit):
        # Can't happen while the trade lock is held; if it does, the caller has a bug.
        raise RuntimeError(f"student {student_id} does not hold offerings {from_unit}")
    course_of = dict(
        conn.execute(
            "SELECT id, course_id FROM offerings WHERE id = ANY(%s)", (list(to_unit),)
        ).fetchall()
    )

    # Everything old out before anything new in, so the two units may overlap each other in time.
    conn.execute(
        "DELETE FROM registration_meetings WHERE registration_id = ANY(%s)", (list(held.values()),)
    )
    left_courses = [held[course_id] for course_id in held.keys() - set(course_of.values())]
    conn.execute("DELETE FROM registrations WHERE id = ANY(%s)", (left_courses,))

    for offering_id in to_unit:
        course_id = course_of[offering_id]
        if course_id in held:  # another class of the same course: the registration keeps its id
            conn.execute(
                "UPDATE registrations SET offering_id = %s WHERE id = %s",
                (offering_id, held[course_id]),
            )
            _save_meetings(conn, held[course_id], student_id, offering_id)
        else:
            # A new course is a new registration, with a new id: a late drop that names the old one
            # finds nothing, instead of dropping the class the student just traded for.
            _insert_registration(conn, student_id, course_id, offering_id)
