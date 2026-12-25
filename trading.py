"""Trade requests: the only code that writes swap_requests.

A request says "I hold this unit, I want that one". ask() saves one and, if it completes a circle of
requests, moves everyone in the circle at once. Finding the circle is the job of cycles.find_cycle, and
moving the seats that of ledger.rotate.

This module knows nothing about HTTP: it raises TradeError for a refusal, and lets UnitError (units.py)
through. Every function runs on the caller's connection. The trade lock and the changes last until the
caller's transaction ends, so commit after each call.
"""

from typing import NamedTuple

import psycopg
from psycopg.rows import class_row

import ledger
import units
from cycles import SwapEdge, Unit, find_cycle

# The most students one swap may involve. It bounds how far the cycle search looks, so each
# request stays fast however many are pending; a longer cycle is simply left pending.
MAX_CYCLE_LENGTH = 5


class TradeError(Exception):
    """A refusal a user can cause. The message is safe to show them."""


class RequestNotFound(TradeError):
    pass


class UnknownWantedOffering(TradeError):
    pass


class TradeConflict(TradeError):
    """The request doesn't fit what is stored: the student's classes, or another request."""


class SwapRequest(NamedTuple):
    """A stored request."""

    id: int
    student_id: int
    from_offering_id: int
    from_lab_offering_id: int | None  # looked up when the request was made
    to_offering_id: int
    to_lab_offering_id: int | None
    idempotency_key: str
    status: str  # pending, executed, cancelled or expired


SELECT_SWAP_REQUEST = """
    SELECT id, student_id, from_offering_id, from_lab_offering_id, to_offering_id, to_lab_offering_id,
           idempotency_key, status
    FROM swap_requests
"""


def read(conn: psycopg.Connection, request_id: int) -> SwapRequest:
    """The stored request, or RequestNotFound."""
    found = (
        conn.cursor(row_factory=class_row(SwapRequest))
        .execute(SELECT_SWAP_REQUEST + "WHERE id = %s", (request_id,))
        .fetchone()
    )
    if found is None:
        raise RequestNotFound("Swap request does not exist")
    return found


def _find_by_key(conn: psycopg.Connection, key: str) -> SwapRequest | None:
    return (
        conn.cursor(row_factory=class_row(SwapRequest))
        .execute(SELECT_SWAP_REQUEST + "WHERE idempotency_key = %s", (key,))
        .fetchone()
    )


# Why a request can't run, as SQL conditions on a row `s` with a swap request's columns. The unit being
# given up never counts against the one wanted. (IS DISTINCT FROM: a lab may be null, and `<> NULL` is
# never true.)
KEEPS = """
    r.student_id = s.student_id
    AND r.offering_id IS DISTINCT FROM s.from_offering_id
    AND r.offering_id IS DISTINCT FROM s.from_lab_offering_id
"""
CLASHES = f"""EXISTS (
    SELECT FROM offering_meetings AS wanted
    JOIN registration_meetings AS held ON held.minutes && wanted.minutes
    JOIN registrations AS r ON r.id = held.registration_id
    WHERE wanted.offering_id IN (s.to_offering_id, s.to_lab_offering_id) AND {KEEPS}
)"""
HOLDS_WANTED_COURSE = f"""EXISTS (
    SELECT FROM offerings AS wanted
    JOIN registrations AS r ON r.course_id = wanted.course_id
    WHERE wanted.id IN (s.to_offering_id, s.to_lab_offering_id) AND {KEEPS}
)"""
# The student must hold every part of the unit given up, and not another part that goes with it.
NO_LONGER_HOLDS_UNIT = f"""(
    EXISTS (
        SELECT FROM unnest(ARRAY[s.from_offering_id, s.from_lab_offering_id]) AS part (id)
        WHERE part.id IS NOT NULL AND NOT EXISTS (
            SELECT FROM registrations AS r
            WHERE r.student_id = s.student_id AND r.offering_id = part.id
        )
    )
    OR EXISTS (
        SELECT FROM offerings AS given
        JOIN offerings AS other
          ON other.theory_offering_id = given.id OR other.id = given.theory_offering_id
        JOIN registrations AS r ON r.offering_id = other.id
        WHERE given.id = s.from_offering_id AND {KEEPS}
    )
)"""


def ask(
    conn: psycopg.Connection,
    *,
    student_id: int,
    from_offering_id: int,
    to_offering_id: int,
    to_lab_offering_id: int | None,
    idempotency_key: str,
) -> tuple[SwapRequest, bool]:
    """Save a request, and run the swap if it completes a circle. The status says which happened.

    Also returns whether the request is new: False means a retry, which gets the stored request back.
    """
    # One transaction: if anything below fails, no request is saved and no registration moves.
    with conn.transaction():
        ledger.lock_trades(conn)

        # Check the key before validating. A retry must get the original answer back, even if
        # the swap has executed since and the student no longer holds from_offering.
        existing = _find_by_key(conn, idempotency_key)
        if existing is not None:
            asked = (student_id, from_offering_id, to_offering_id, to_lab_offering_id)
            if asked != (
                existing.student_id,
                existing.from_offering_id,
                existing.to_offering_id,
                existing.to_lab_offering_id,
            ):
                raise TradeConflict("Idempotency key was already used for a different swap request")
            return existing, False

        held = units.held_unit(conn, student_id, from_offering_id)
        if held is None:
            raise TradeConflict("Student is not registered in from_offering")
        if held[0] != from_offering_id:
            raise units.UnitError("Use the theory class as from_offering")

        try:
            wanted = units.wanted_unit(conn, held, to_offering_id, to_lab_offering_id)
        except ledger.UnknownOffering:
            raise UnknownWantedOffering("to_offering does not exist") from None
        if wanted == held:
            raise units.UnitError("Student already holds what they want")

        from_lab_id = held[1] if len(held) == 2 else None
        row = (student_id, from_offering_id, from_lab_id, to_offering_id, to_lab_offering_id)
        holds_course, clashes = conn.execute(
            f"""
            SELECT {HOLDS_WANTED_COURSE}, {CLASHES}
            FROM (VALUES (%s::bigint, %s::bigint, %s::bigint, %s::bigint, %s::bigint)) AS s
                (student_id, from_offering_id, from_lab_offering_id, to_offering_id, to_lab_offering_id)
            """,
            row,
        ).fetchone()
        if holds_course:
            raise TradeConflict("Student already holds the wanted course")
        if clashes:
            raise TradeConflict("to_offering clashes with the student's timetable")

        try:
            with conn.transaction():
                request_id = conn.execute(
                    """
                    INSERT INTO swap_requests
                        (student_id, from_offering_id, from_lab_offering_id,
                         to_offering_id, to_lab_offering_id, idempotency_key)
                    VALUES (%s, %s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (*row, idempotency_key),
                ).fetchone()[0]
        except psycopg.errors.UniqueViolation:
            # uq_swap_one_pending: one pending request per student per unit given up. (It can't be the
            # idempotency key: only one request is created at a time, and we have just looked it up.)
            raise TradeConflict(
                "Student already has a pending swap request from this offering"
            ) from None

        execute_cycle(conn, SwapEdge(request_id, student_id, held, wanted))
        return read(conn, request_id), True


def cancel(conn: psycopg.Connection, request_id: int) -> SwapRequest:
    """Cancel a pending request. Cancelling it again gives the same answer."""
    # Before reading the request: while we hold the lock, no circle can be using it.
    ledger.lock_trades(conn)
    found = read(conn, request_id)
    if found.status == "cancelled":
        return found  # a retried cancel gets the same answer
    if found.status != "pending":
        raise TradeConflict(f"Swap request was already {found.status}")

    conn.execute(
        "UPDATE swap_requests SET status = 'cancelled', updated_at = now() WHERE id = %s",
        (request_id,),
    )
    return found._replace(status="cancelled")


def cancel_for_dropped_unit(conn: psycopg.Connection, student_id: int, unit: Unit) -> None:
    """Cancel the student's pending requests to give up this unit: they can never run now.

    The caller must hold the trade lock (shared is enough), so that no circle is using them.
    """
    conn.execute(
        """
        UPDATE swap_requests SET status = 'cancelled', updated_at = now()
        WHERE student_id = %s AND from_offering_id = ANY(%s) AND status = 'pending'
        """,
        (student_id, list(unit)),
    )


def expire_unusable(conn: psycopg.Connection, request_ids: list[int]) -> set[int]:
    """Expire those of these pending requests that can't run any more, and return their ids.

    A request can't run if:
    - its student no longer holds exactly the unit given up. A drop cancels such requests already, so
      this is a safety net (say, a registration removed outside the API).
    - the wanted unit clashes with a class the student has registered for since asking.
    - the student has got a class of the wanted course since asking, by registering or by another trade.
    """
    expired = conn.execute(
        f"""
        UPDATE swap_requests AS s SET status = 'expired', updated_at = now()
        WHERE s.id = ANY(%s) AND s.status = 'pending'
          AND ({NO_LONGER_HOLDS_UNIT} OR {CLASHES} OR {HOLDS_WANTED_COURSE})
        RETURNING s.id
        """,
        (request_ids,),
    )
    return {request_id for (request_id,) in expired}


def pending_requests(conn: psycopg.Connection) -> list[SwapEdge]:
    """Every pending request, oldest first. Some may not be able to run any more: see expire_unusable."""
    rows = conn.execute(
        """
        SELECT id, student_id, from_offering_id, from_lab_offering_id, to_offering_id, to_lab_offering_id
        FROM swap_requests WHERE status = 'pending'
        ORDER BY created_at, id
        """
    ).fetchall()
    return [
        SwapEdge(request_id, student_id, unit_of(from_id, from_lab), unit_of(to_id, to_lab))
        for request_id, student_id, from_id, from_lab, to_id, to_lab in rows
    ]


def unit_of(offering_id: int, lab_offering_id: int | None) -> Unit:
    return (offering_id,) if lab_offering_id is None else (offering_id, lab_offering_id)


def execute_cycle(conn: psycopg.Connection, new: SwapEdge) -> None:
    """Run the shortest swap cycle that includes the new request, if there is one.

    Every student in the cycle moves along their request, all in the caller's transaction:
    either everyone moves or, if anything fails, nobody does. The requests' status says what
    happened. The caller must hold the trade lock.
    """
    pending = pending_requests(conn)
    if expire_unusable(conn, [new.request_id]):
        return  # the student registered for something in its way just after it was checked
    while True:
        cycle = find_cycle(new, pending, max_length=MAX_CYCLE_LENGTH)
        if cycle is None:
            return

        # Check only the requests in this cycle, not every pending one: everyone who trades is waiting
        # for the lock we hold, and with 2,000 pending, checking them all took most of the time.
        # If one can't run, look again without it, because another cycle may work.
        in_cycle = [edge.request_id for edge in cycle]
        expired = expire_unusable(conn, in_cycle)
        if not expired:
            # The swap itself. A cycle is balanced (every offering in it loses one student and gains
            # one), so the ledger accepts it and no seat is ever free for an outsider to take.
            try:
                ledger.rotate(conn, [(edge.student_id, edge.from_unit, edge.to_unit) for edge in cycle])
                break
            except (ledger.Clash, ledger.AlreadyInCourse):
                # The trade lock doesn't stop a student registering for a course, so one of them took a
                # clashing class, or the wanted course, after the check. Nobody moved. If we gave up
                # here, two requests that complete each other could both stay pending for good.
                expired = expire_unusable(conn, in_cycle)
                if not expired:
                    return  # can't happen: what refused the move is committed, so its request expires
        if new.request_id in expired:
            return
        pending = [edge for edge in pending if edge.request_id not in expired]

    request_ids = [edge.request_id for edge in cycle]
    marked = conn.execute(
        """
        UPDATE swap_requests SET status = 'executed', updated_at = now()
        WHERE id = ANY(%s) AND status = 'pending'
        """,
        (request_ids,),
    ).rowcount
    if marked != len(cycle):
        raise RuntimeError("a swap request changed while the trade lock was held")
