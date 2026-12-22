"""The registration ledger: the only code that writes registrations, their meetings, or seats_taken.

Every change keeps each offering's seats_taken equal to the number of registrations in it. The ledger knows
nothing about HTTP or swap requests, so any booking system could use it. Every function runs inside the
caller's transaction and never commits or rolls back; it uses savepoints only to undo its own partial work.
"""

from collections import Counter
from typing import NamedTuple

import psycopg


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


class Removal(NamedTuple):
    student_id: int
    offering_id: int


def lock_course(conn: psycopg.Connection, offering_id: int) -> None:
    """Lock every offering of this offering's course, lowest id first.

    A cycle can pass through any offering of the course, so every swap request and every cancel
    in the course takes these locks first and they run one at a time: two requests that close
    the same cycle can't miss each other, a pending request can't be used by two cycles, and a
    request can't be cancelled while a cycle is using it. Locking in the same order everywhere
    means no deadlocks. (An offering's course never changes, so reading it before locking is safe.)
    """
    conn.execute(
        """
        SELECT 1 FROM offerings
        WHERE course_id = (SELECT course_id FROM offerings WHERE id = %s)
        ORDER BY id
        FOR UPDATE
        """,
        (offering_id,),
    )


def _lock_students(conn: psycopg.Connection, student_ids: list[int]) -> int:
    """Lock the students' rows, lowest id first, and return how many exist.

    Taken before writing any class times, and always after the offering locks. The exclusion
    constraint alone would keep clashes out, but PostgreSQL inserts a row before checking it, so two
    simultaneous inserts for one student can each wait for the other: a deadlock. With this lock the
    second one waits before inserting, then gets a clean Clash. Lowest id first, so two swaps in
    different courses that share students can't deadlock either.
    (NO KEY UPDATE, so inserting rows that merely refer to the student doesn't have to wait.)
    """
    return conn.execute(
        "SELECT 1 FROM students WHERE id = ANY(%s) ORDER BY id FOR NO KEY UPDATE", (student_ids,)
    ).rowcount


def place(conn: psycopg.Connection, student_id: int, offering_id: int) -> Placement:
    """Give the student a seat in the offering, if one is free, and register them in it."""
    try:
        # Taking the seat and inserting the registration succeed or fail together.
        with conn.transaction():
            # Take a seat only if one is free. The UPDATE also locks this offering row,
            # so two requests for the last seat run one after the other, never both.
            seat = conn.execute(
                """
                UPDATE offerings
                SET seats_taken = seats_taken + 1
                WHERE id = %s AND seats_taken < capacity
                RETURNING course_id
                """,
                (offering_id,),
            ).fetchone()

            if seat is None:
                exists = conn.execute(
                    "SELECT 1 FROM offerings WHERE id = %s", (offering_id,)
                ).fetchone()
                if exists is None:
                    raise UnknownOffering("Offering does not exist")
                raise OfferingFull("Offering is full")

            if _lock_students(conn, [student_id]) == 0:
                raise UnknownStudent("Student does not exist")

            course_id = seat[0]
            row = conn.execute(
                """
                INSERT INTO registrations (student_id, course_id, offering_id)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (student_id, course_id, offering_id),
            ).fetchone()
            # After the registration, so "already registered for this course" wins over a clash.
            _save_meetings(conn, row[0], student_id, offering_id)
    except psycopg.errors.ExclusionViolation:
        raise Clash("Offering clashes with the student's timetable") from None
    except psycopg.errors.UniqueViolation:
        # UNIQUE (student_id, course_id): one offering per course per student.
        raise AlreadyInCourse("Student is already registered for this course") from None

    return Placement(row[0], course_id)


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


def remove(conn: psycopg.Connection, registration_id: int) -> Removal:
    """Delete the registration and give its seat back to the offering it was really in.

    Takes the course locks, which stay held until the caller's transaction ends, so whatever the
    caller does next in that transaction (such as cancelling the student's swap requests) is covered too.
    """
    found = conn.execute(
        "SELECT offering_id FROM registrations WHERE id = %s", (registration_id,)
    ).fetchone()
    if found is None:
        raise RegistrationNotFound("Registration does not exist")

    # This read took no lock, so a swap may move the registration before we get the locks. But a
    # swap never leaves the course, so locking this offering's course covers wherever it is now,
    # and once we hold the locks no swap can move it.
    lock_course(conn, found[0])

    with conn.transaction():  # the delete and the seat count change together
        removed = conn.execute(
            "DELETE FROM registrations WHERE id = %s RETURNING student_id, offering_id",
            (registration_id,),
        ).fetchone()
        if removed is None:
            raise RegistrationNotFound("Registration does not exist")  # dropped while we waited
        conn.execute(
            "UPDATE offerings SET seats_taken = seats_taken - 1 WHERE id = %s", (removed[1],)
        )
    return Removal(*removed)


def rotate(conn: psycopg.Connection, moves: list[tuple[int, int, int]]) -> None:
    """Move every (student_id, from_offering, to_offering) at once: everyone moves, or nobody does.

    The moves must be balanced: each offering is given up exactly as often as it is taken, so every
    offering loses as many students as it gains, seats_taken never changes, and no seat is ever free
    for anyone outside the moves to take. That is why full offerings can swap. A swap cycle is always
    balanced; anything else is a bug in the caller and raises ValueError before anyone moves.

    Raises Clash, with nobody moved, if a move would give a student two classes at the same time.
    """
    students = [student_id for student_id, _, _ in moves]
    if len(set(students)) != len(students):
        raise ValueError("a student appears in more than one move")
    if Counter(from_id for _, from_id, _ in moves) != Counter(to_id for _, _, to_id in moves):
        raise ValueError("unbalanced moves: every offering must lose as many students as it gains")
    if not moves:
        return

    lock_course(conn, moves[0][1])
    try:
        with conn.transaction():  # all the moves, or none of them
            _lock_students(conn, students)
            for student_id, from_id, to_id in moves:
                _move(conn, student_id, from_id, to_id)
    except psycopg.errors.ExclusionViolation:
        raise Clash("A move clashes with a student's timetable") from None


def _move(conn: psycopg.Connection, student_id: int, from_id: int, to_id: int) -> None:
    moved = conn.execute(
        """
        UPDATE registrations SET offering_id = %s WHERE student_id = %s AND offering_id = %s
        RETURNING id
        """,
        (to_id, student_id, from_id),
    ).fetchone()
    if moved is None:
        # Can't happen while the course locks are held; if it does, the caller has a bug.
        raise RuntimeError(f"student {student_id} does not hold offering {from_id}")
    # Old times out before new times in, so the two offerings may overlap each other.
    conn.execute("DELETE FROM registration_meetings WHERE registration_id = %s", moved)
    _save_meetings(conn, moved[0], student_id, to_id)
