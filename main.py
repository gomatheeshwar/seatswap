from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Response, status
from psycopg.rows import dict_row
from pydantic import BaseModel, ConfigDict, Field, model_validator

from cycles import SwapEdge, find_cycle
from db import get_connection

app = FastAPI(title="SeatSwap")

# The most students one swap may involve. It bounds how far the cycle search looks, so each
# request stays fast however many are pending; a longer cycle is simply left pending.
MAX_CYCLE_LENGTH = 5


class InputModel(BaseModel):
    """Base for request bodies: trim strings, reject empty strings and unknown fields."""

    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1, extra="forbid")


class StudentCreate(InputModel):
    reg_no: str
    name: str


class Student(StudentCreate):
    id: int


class CourseCreate(InputModel):
    code: str
    title: str


class Course(CourseCreate):
    id: int


class OfferingCreate(InputModel):
    course_id: int = Field(gt=0)
    faculty_name: str
    slot_code: str
    capacity: int = Field(ge=0)


class Offering(OfferingCreate):
    id: int
    seats_taken: int


class RegistrationCreate(InputModel):
    student_id: int = Field(gt=0)
    offering_id: int = Field(gt=0)


class Registration(RegistrationCreate):
    id: int
    course_id: int


class SwapRequestCreate(InputModel):
    student_id: int = Field(gt=0)
    from_offering_id: int = Field(gt=0)
    to_offering_id: int = Field(gt=0)
    idempotency_key: str = Field(max_length=200)

    @model_validator(mode="after")
    def offerings_differ(self):
        if self.from_offering_id == self.to_offering_id:
            raise ValueError("from_offering_id and to_offering_id must be different")
        return self


class SwapRequest(SwapRequestCreate):
    id: int
    status: Literal["pending", "executed", "cancelled", "expired"]


class ErrorResponse(BaseModel):
    detail: str


def get_db():
    with get_connection() as conn:
        yield conn


# One connection per request; it commits after the endpoint returns, or rolls back on error.
DbConn = Annotated[psycopg.Connection, Depends(get_db, scope="function")]


@app.post(
    "/students",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Registration number already exists",
        }
    },
)
def create_student(student: StudentCreate, conn: DbConn) -> Student:
    row = conn.execute(
        """
        INSERT INTO students (reg_no, name)
        VALUES (%s, %s)
        ON CONFLICT (reg_no) DO NOTHING
        RETURNING id
        """,
        (student.reg_no, student.name),
    ).fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Registration number already exists",
        )

    return Student(id=row[0], **student.model_dump())


@app.post(
    "/courses",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Course code already exists",
        }
    },
)
def create_course(course: CourseCreate, conn: DbConn) -> Course:
    row = conn.execute(
        """
        INSERT INTO courses (code, title)
        VALUES (%s, %s)
        ON CONFLICT (code) DO NOTHING
        RETURNING id
        """,
        (course.code, course.title),
    ).fetchone()

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course code already exists",
        )

    return Course(id=row[0], **course.model_dump())


@app.post(
    "/offerings",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "Course ID does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Offering already exists for this course, faculty and slot",
        },
    },
)
def create_offering(offering: OfferingCreate, conn: DbConn) -> Offering:
    try:
        # Savepoint: if the INSERT fails, undo only this block and keep the connection usable.
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (course_id, faculty_name, slot_code) DO NOTHING
                RETURNING id, seats_taken
                """,
                (
                    offering.course_id,
                    offering.faculty_name,
                    offering.slot_code,
                    offering.capacity,
                ),
            ).fetchone()
    except psycopg.errors.ForeignKeyViolation:
        # The database refused course_id because no course has that id.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Course ID does not exist",
        ) from None

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Offering already exists for this course, faculty and slot",
        )

    return Offering(id=row[0], seats_taken=row[1], **offering.model_dump())


@app.post(
    "/registrations",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "Student or offering does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Offering is full, or student already registered for this course",
        },
    },
)
def create_registration(registration: RegistrationCreate, conn: DbConn) -> Registration:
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
                (registration.offering_id,),
            ).fetchone()

            if seat is None:
                exists = conn.execute(
                    "SELECT 1 FROM offerings WHERE id = %s", (registration.offering_id,)
                ).fetchone()
                if exists is None:
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail="Offering does not exist",
                    )
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Offering is full",
                )

            course_id = seat[0]
            row = conn.execute(
                """
                INSERT INTO registrations (student_id, course_id, offering_id)
                VALUES (%s, %s, %s)
                RETURNING id
                """,
                (registration.student_id, course_id, registration.offering_id),
            ).fetchone()
    except psycopg.errors.UniqueViolation:
        # UNIQUE (student_id, course_id): one offering per course per student.
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Student is already registered for this course",
        ) from None
    except psycopg.errors.ForeignKeyViolation:
        # The offering was found above, so the missing row must be the student.
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Student does not exist",
        ) from None

    return Registration(id=row[0], course_id=course_id, **registration.model_dump())


@app.delete(
    "/registrations/{registration_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Registration does not exist",
        },
    },
)
def drop_registration(registration_id: int, conn: DbConn) -> None:
    not_found = HTTPException(
        status_code=status.HTTP_404_NOT_FOUND,
        detail="Registration does not exist",
    )

    while True:
        found = conn.execute(
            "SELECT offering_id, student_id FROM registrations WHERE id = %s",
            (registration_id,),
        ).fetchone()
        if found is None:
            raise not_found  # never existed, or another request dropped it first
        offering_id, student_id = found

        # Giving the seat back and deleting the registration succeed or fail together.
        with conn.transaction():
            # Lock the offering row first, the same order create_registration uses,
            # so a register and a drop can never wait on each other in a circle (deadlock).
            conn.execute("SELECT 1 FROM offerings WHERE id = %s FOR UPDATE", (offering_id,))
            # Delete only if the registration is still in the offering we locked. The read
            # above took no lock, so while we waited, a swap may have moved it elsewhere.
            deleted = conn.execute(
                "DELETE FROM registrations WHERE id = %s AND offering_id = %s RETURNING id",
                (registration_id, offering_id),
            ).fetchone()
            if deleted is not None:
                # Give the seat back only now that we know this request removed the
                # registration, and to the offering it was really in.
                conn.execute(
                    "UPDATE offerings SET seats_taken = seats_taken - 1 WHERE id = %s",
                    (offering_id,),
                )
                # The student's requests to give up this offering can never run now. Swaps in
                # this course also lock this offering, so none can be using them meanwhile.
                conn.execute(
                    """
                    UPDATE swap_requests SET status = 'cancelled', updated_at = now()
                    WHERE student_id = %s AND from_offering_id = %s AND status = 'pending'
                    """,
                    (student_id, offering_id),
                )
                return

        # Nothing was deleted: it was dropped by someone else, or moved by a swap. Nothing
        # has changed, so roll back to release the lock, then look it up again.
        conn.rollback()


SELECT_SWAP_REQUEST = """
    SELECT id, student_id, from_offering_id, to_offering_id, idempotency_key, status
    FROM swap_requests
"""


def swap_request_by_id(conn: psycopg.Connection, swap_request_id: int) -> SwapRequest | None:
    row = (
        conn.cursor(row_factory=dict_row)
        .execute(SELECT_SWAP_REQUEST + "WHERE id = %s", (swap_request_id,))
        .fetchone()
    )
    return SwapRequest(**row) if row else None


def swap_request_by_key(conn: psycopg.Connection, key: str) -> SwapRequest | None:
    row = (
        conn.cursor(row_factory=dict_row)
        .execute(SELECT_SWAP_REQUEST + "WHERE idempotency_key = %s", (key,))
        .fetchone()
    )
    return SwapRequest(**row) if row else None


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


def replay(existing: SwapRequest, request: SwapRequestCreate, response: Response) -> SwapRequest:
    """Answer a retry: the same request gets the stored one back; a different one is refused."""
    if existing.model_dump(include=set(SwapRequestCreate.model_fields)) != request.model_dump():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency key was already used for a different swap request",
        )
    response.status_code = status.HTTP_200_OK
    return existing


@app.post(
    "/swap-requests",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": SwapRequest,
            "description": "Retry: this idempotency key was already used; the stored request is returned",
        },
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "to_offering does not exist or is in a different course",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Student does not hold from_offering, already has a pending request "
            "from it, or the idempotency key was used for a different request",
        },
    },
)
def create_swap_request(
    swap: SwapRequestCreate, conn: DbConn, response: Response
) -> SwapRequest:
    # One transaction: if anything below fails, no request is saved and no registration moves.
    with conn.transaction():
        lock_course(conn, swap.from_offering_id)

        # Check the key before validating. A retry must get the original answer back, even if
        # the swap has executed since and the student no longer holds from_offering.
        existing = swap_request_by_key(conn, swap.idempotency_key)
        if existing is not None:
            return replay(existing, swap, response)

        held = conn.execute(
            "SELECT course_id FROM registrations WHERE student_id = %s AND offering_id = %s",
            (swap.student_id, swap.from_offering_id),
        ).fetchone()
        if held is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Student is not registered in from_offering",
            )

        target = conn.execute(
            "SELECT course_id FROM offerings WHERE id = %s", (swap.to_offering_id,)
        ).fetchone()
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="to_offering does not exist",
            )
        if target[0] != held[0]:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="to_offering is in a different course",
            )

        try:
            with conn.transaction():
                row = conn.execute(
                    """
                    INSERT INTO swap_requests
                        (student_id, from_offering_id, to_offering_id, idempotency_key)
                    VALUES (%s, %s, %s, %s)
                    ON CONFLICT (idempotency_key) DO NOTHING
                    RETURNING id
                    """,
                    (
                        swap.student_id,
                        swap.from_offering_id,
                        swap.to_offering_id,
                        swap.idempotency_key,
                    ),
                ).fetchone()
        except psycopg.errors.UniqueViolation:
            # uq_swap_one_pending: one pending request per student per offering given up.
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Student already has a pending swap request from this offering",
            ) from None

        if row is None:
            # A request with the same key but other offerings was saved since our lookup.
            return replay(swap_request_by_key(conn, swap.idempotency_key), swap, response)

        new_edge = SwapEdge(row[0], swap.from_offering_id, swap.to_offering_id)
        executed = execute_cycle(conn, course_id=held[0], new=new_edge)

    return SwapRequest(
        id=row[0], status="executed" if executed else "pending", **swap.model_dump()
    )


def move_registration(conn: psycopg.Connection, student_id: int, from_id: int, to_id: int):
    moved = conn.execute(
        "UPDATE registrations SET offering_id = %s WHERE student_id = %s AND offering_id = %s",
        (to_id, student_id, from_id),
    ).rowcount
    if moved != 1:
        # Can't happen while the offering locks are held; if it does, roll everything back.
        raise RuntimeError(f"student {student_id} no longer holds offering {from_id}")


def execute_cycle(conn: psycopg.Connection, course_id: int, new: SwapEdge) -> bool:
    """Run the shortest swap cycle that includes the new request, if there is one.

    Every student in the cycle moves along their request, all in the caller's transaction:
    either everyone moves or, if anything fails, nobody does. The caller must hold the locks
    on every offering of the course.
    """
    # Expire requests whose student no longer holds the offering they offered. A drop cancels
    # them already, so this is a safety net (say, a registration removed outside the API): such
    # a request could never run, and leaving it in the graph would let the search build a cycle
    # that can't be carried out.
    conn.execute(
        """
        UPDATE swap_requests AS s SET status = 'expired', updated_at = now()
        FROM offerings AS o
        WHERE o.id = s.from_offering_id AND o.course_id = %s AND s.status = 'pending'
          AND NOT EXISTS (
              SELECT 1 FROM registrations AS r
              WHERE r.student_id = s.student_id AND r.offering_id = s.from_offering_id
          )
        """,
        (course_id,),
    )

    # Every request still pending in this course, oldest first (find_cycle relies on the order).
    rows = conn.execute(
        """
        SELECT s.id, s.student_id, s.from_offering_id, s.to_offering_id
        FROM swap_requests AS s
        JOIN offerings AS o ON o.id = s.from_offering_id
        WHERE o.course_id = %s AND s.status = 'pending'
        ORDER BY s.created_at, s.id
        """,
        (course_id,),
    ).fetchall()
    student_of = {request_id: student_id for request_id, student_id, _, _ in rows}
    pending = [SwapEdge(request_id, from_id, to_id) for request_id, _, from_id, to_id in rows]

    cycle = find_cycle(new, pending, max_length=MAX_CYCLE_LENGTH)
    if cycle is None:
        return False

    # The swap itself. Every offering in the cycle loses one student and gains one, so seat
    # counts never change and no seat is ever free for a student outside the cycle to take.
    for edge in cycle:
        move_registration(
            conn, student_of[edge.request_id], edge.from_offering, edge.to_offering
        )

    request_ids = [edge.request_id for edge in cycle]
    marked = conn.execute(
        """
        UPDATE swap_requests SET status = 'executed', updated_at = now()
        WHERE id = ANY(%s) AND status = 'pending'
        """,
        (request_ids,),
    ).rowcount
    if marked != len(cycle):
        raise RuntimeError("a swap request changed while its offerings were locked")
    return True


@app.get(
    "/swap-requests/{swap_request_id}",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Swap request does not exist",
        },
    },
)
def get_swap_request(swap_request_id: int, conn: DbConn) -> SwapRequest:
    found = swap_request_by_id(conn, swap_request_id)
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Swap request does not exist",
        )
    return found



@app.post(
    "/swap-requests/{swap_request_id}/cancel",
    responses={
        status.HTTP_404_NOT_FOUND: {
            "model": ErrorResponse,
            "description": "Swap request does not exist",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Swap request was already executed or expired",
        },
    },
)
def cancel_swap_request(swap_request_id: int, conn: DbConn) -> SwapRequest:
    found = swap_request_by_id(conn, swap_request_id)
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Swap request does not exist",
        )

    lock_course(conn, found.from_offering_id)
    # Read it again now that we hold the locks: a cycle may have executed it while we waited.
    found = swap_request_by_id(conn, swap_request_id)
    if found.status == "cancelled":
        return found  # a retried cancel gets the same answer
    if found.status != "pending":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Swap request was already {found.status}",
        )

    conn.execute(
        "UPDATE swap_requests SET status = 'cancelled', updated_at = now() WHERE id = %s",
        (swap_request_id,),
    )
    return found.model_copy(update={"status": "cancelled"})
