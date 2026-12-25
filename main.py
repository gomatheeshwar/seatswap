import re
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from psycopg.rows import dict_row
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import ledger
import units
from cycles import SwapEdge, Unit, find_cycle
from db import POOL_SIZE, Slots, make_pool


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Keep one connection pool for as long as the server runs."""
    with make_pool() as app.state.pool:
        yield


app = FastAPI(title="SeatSwap", lifespan=lifespan)

# The HTTP status for each refusal the ledger can raise. The ledger's message becomes the response detail.
LEDGER_ERROR_STATUS = {
    ledger.OfferingFull: status.HTTP_409_CONFLICT,
    ledger.AlreadyInCourse: status.HTTP_409_CONFLICT,
    ledger.Clash: status.HTTP_409_CONFLICT,
    ledger.UnknownStudent: status.HTTP_400_BAD_REQUEST,
    ledger.UnknownOffering: status.HTTP_400_BAD_REQUEST,
    ledger.RegistrationNotFound: status.HTTP_404_NOT_FOUND,
}


@app.exception_handler(ledger.LedgerError)
async def ledger_error(request: Request, error: ledger.LedgerError) -> JSONResponse:
    # The request's transaction has already rolled back: FastAPI passes the error through
    # get_db before it reaches this handler.
    return JSONResponse(status_code=LEDGER_ERROR_STATUS[type(error)], content={"detail": str(error)})


@app.exception_handler(units.UnitError)
async def unit_error(request: Request, error: units.UnitError) -> JSONResponse:
    return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"detail": str(error)})


@app.exception_handler(PoolTimeout)
async def database_unavailable(request: Request, error: PoolTimeout) -> JSONResponse:
    # db_slots lets in only as many requests as there are connections, so waiting this long for one
    # means that PostgreSQL can't be reached. Nothing was changed, so the client can safely try again.
    return JSONResponse(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        content={"detail": "The database can't be reached; try again shortly"},
    )


# The most students one swap may involve. It bounds how far the cycle search looks, so each
# request stays fast however many are pending; a longer cycle is simply left pending.
MAX_CYCLE_LENGTH = 5


class InputModel(BaseModel):
    """Base for request bodies: trim strings, reject empty strings, NUL characters and unknown fields."""

    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1, extra="forbid")

    @field_validator("*")
    @classmethod
    def no_nul(cls, value):
        if isinstance(value, str) and "\0" in value:
            raise ValueError("must not contain a NUL character")  # PostgreSQL can't store one
        return value


# Text needs a limit, because PostgreSQL refuses an index entry over about 2,700 bytes. An offering's
# faculty and slots share one: 2 x 200 characters of at most 4 bytes fit.
Code = Annotated[str, Field(max_length=50)]
Text = Annotated[str, Field(max_length=200)]
MAX_INT = 2**31 - 1  # the largest number an INT column holds


class StudentCreate(InputModel):
    reg_no: Code
    name: Text


class Student(StudentCreate):
    id: int


class CourseCreate(InputModel):
    code: Code
    title: Text
    theory_course_id: int | None = Field(default=None, gt=0)  # only on a lab course


class Course(CourseCreate):
    id: int


def natural_order(slot: str) -> list[str | int]:
    """Sort key that compares the numbers in a slot name as numbers: L9 before L10."""
    # re.split with a group alternates text and digits ('L10' -> ['L', '10', '']), so the keys line up.
    return [int(part) if i % 2 else part for i, part in enumerate(re.split(r"(\d+)", slot))]


class OfferingCreate(InputModel):
    course_id: int = Field(gt=0)
    faculty_name: Text
    slot_code: Text
    capacity: int = Field(ge=0, le=MAX_INT)
    theory_offering_id: int | None = Field(default=None, gt=0)  # only on a lab: its theory class

    @field_validator("slot_code")
    @classmethod
    def join_slot_pieces(cls, slot_code: str) -> str:
        """' TA1 + A1 ' -> 'A1+TA1': one spelling per set of slots, so duplicates are caught."""
        pieces = [piece.strip() for piece in slot_code.split("+")]
        if "" in pieces:
            raise ValueError("slot_code has an empty piece")
        if len(set(pieces)) < len(pieces):
            raise ValueError("slot_code repeats a slot")
        return "+".join(sorted(pieces, key=natural_order))


class Offering(OfferingCreate):
    id: int
    seats_taken: int


class RegistrationCreate(InputModel):
    student_id: int = Field(gt=0)
    offering_id: int = Field(gt=0)
    lab_offering_id: int | None = Field(default=None, gt=0)  # needed if the course has a lab
    repeating: bool = False  # passed one part and failed the other: take only offering_id


class LabRegistration(BaseModel):
    id: int
    offering_id: int
    course_id: int


class Registration(BaseModel):
    id: int
    student_id: int
    offering_id: int
    course_id: int
    lab: LabRegistration | None


class SwapRequestCreate(InputModel):
    student_id: int = Field(gt=0)
    from_offering_id: int = Field(gt=0)
    to_offering_id: int = Field(gt=0)
    to_lab_offering_id: int | None = Field(default=None, gt=0)  # needed if the wanted course has a lab
    idempotency_key: Text

    @model_validator(mode="after")
    def offerings_differ(self):
        # With a lab given it may be a change of lab group: the same theory class with another lab.
        if self.from_offering_id == self.to_offering_id and self.to_lab_offering_id is None:
            raise ValueError("from_offering_id and to_offering_id must be different")
        return self


class SwapRequest(SwapRequestCreate):
    id: int
    from_lab_offering_id: int | None  # looked up when the request was made
    status: Literal["pending", "executed", "cancelled", "expired"]


class ErrorResponse(BaseModel):
    detail: str


# Wait here for a turn, not inside the pool: requests waiting in the pool would use up the worker
# threads that the requests holding its connections need to finish.
db_slots = Slots(POOL_SIZE)

# Trade requests run one at a time anyway (ledger.lock_trades). Letting only a few wait for that lock
# leaves the other connections free, so registering never queues behind a crowd of trades.
trade_slots = Slots(4)
TRADE_TURN = [Depends(trade_slots, scope="function")]  # on a route, so it comes before the connection


def get_db(request: Request, _: Annotated[None, Depends(db_slots, scope="function")]):
    with request.app.state.pool.connection() as conn:
        yield conn


# One borrowed connection per request; it commits after the endpoint returns, or rolls back on error.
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
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "Theory course does not exist, or is itself a lab course",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Course code already exists, or the theory course already has a lab course "
            "or students",
        },
    },
)
def create_course(course: CourseCreate, conn: DbConn) -> Course:
    if course.theory_course_id is not None:
        # The lock waits for every student who is taking this theory course right now, and makes later
        # ones wait for us: see units.chosen_unit. So the check for students below can't miss anyone.
        theory = conn.execute(
            "SELECT theory_course_id FROM courses WHERE id = %s FOR UPDATE", (course.theory_course_id,)
        ).fetchone()
        if theory is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST, detail="Theory course does not exist"
            )
        if theory[0] is not None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="A lab course can't have a lab of its own",
            )
        # Those students would be left with half a course, and couldn't add the lab without dropping
        # the theory. So a lab course has to be entered before registration for the theory starts.
        in_use = conn.execute(
            """
            SELECT EXISTS (SELECT FROM registrations WHERE course_id = %(theory)s)
                OR EXISTS (
                    SELECT FROM swap_requests AS s JOIN offerings AS o ON o.id = s.to_offering_id
                    WHERE s.status = 'pending' AND o.course_id = %(theory)s
                )
            """,
            {"theory": course.theory_course_id},
        ).fetchone()[0]
        if in_use:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Students already hold or want a class of that theory course",
            )

    try:
        # Savepoint: if the INSERT fails, undo only this block and keep the connection usable.
        with conn.transaction():
            row = conn.execute(
                """
                INSERT INTO courses (code, title, theory_course_id)
                VALUES (%s, %s, %s)
                ON CONFLICT (code) DO NOTHING
                RETURNING id
                """,
                (course.code, course.title, course.theory_course_id),
            ).fetchone()
    except psycopg.errors.UniqueViolation:
        # A duplicate code does nothing instead of failing, so this is UNIQUE (theory_course_id).
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT, detail="That course already has a lab course"
        ) from None

    if row is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Course code already exists",
        )

    return Course(id=row[0], **course.model_dump())


def check_slots(conn: psycopg.Connection, slots: list[str]) -> None:
    """400 for slots missing from the timetable, or overlapping each other: no one could register for those."""
    unknown = conn.execute(
        """
        SELECT slot FROM unnest(%s::text[]) WITH ORDINALITY AS given (slot, position)
        WHERE NOT EXISTS (SELECT FROM slot_meetings m WHERE m.slot = given.slot)
        ORDER BY position LIMIT 1
        """,
        (slots,),
    ).fetchone()
    if unknown:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown slot: {unknown[0]}")

    overlap = conn.execute(
        """
        SELECT a.slot, b.slot
        FROM unnest(%(slots)s::text[]) WITH ORDINALITY AS a (slot, position)
        JOIN unnest(%(slots)s::text[]) WITH ORDINALITY AS b (slot, position) ON a.position < b.position
        WHERE EXISTS (
            SELECT FROM slot_meetings ma JOIN slot_meetings mb ON ma.minutes && mb.minutes
            WHERE ma.slot = a.slot AND mb.slot = b.slot
        )
        ORDER BY a.position, b.position LIMIT 1
        """,
        {"slots": slots},
    ).fetchone()
    if overlap:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Slots {overlap[0]} and {overlap[1]} overlap"
        )


def theory_course_for(conn: psycopg.Connection, offering: OfferingCreate) -> int | None:
    """The theory course of the new offering's course, or None if that isn't a lab course.

    400 if the course is unknown, or the offering's link to a theory class is missing, wrong or
    unwanted. (Links are set when a course or offering is created and never change, so nothing
    checked here can be out of date by the time the offering is inserted.)
    """

    def refuse(detail: str) -> HTTPException:
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)

    course = conn.execute(
        "SELECT theory_course_id FROM courses WHERE id = %s", (offering.course_id,)
    ).fetchone()
    if course is None:
        raise refuse("Course ID does not exist")
    theory_course_id = course[0]

    if theory_course_id is None:
        if offering.theory_offering_id is not None:
            raise refuse("Only a lab can have a theory class")
        return None
    if offering.theory_offering_id is None:
        raise refuse("A lab must name its theory class")

    in_theory_course = conn.execute(
        "SELECT 1 FROM offerings WHERE id = %s AND course_id = %s",
        (offering.theory_offering_id, theory_course_id),
    ).fetchone()
    if in_theory_course is None:
        raise refuse("Theory class is not in this lab's theory course")

    overlap = conn.execute(
        """
        SELECT 1 FROM slot_meetings AS lab
        JOIN offering_meetings AS theory ON theory.minutes && lab.minutes
        WHERE lab.slot = ANY(%s) AND theory.offering_id = %s
        LIMIT 1
        """,
        (offering.slot_code.split("+"), offering.theory_offering_id),
    ).fetchone()
    if overlap is not None:
        raise refuse("Lab overlaps its theory class")  # nobody could register for the pair
    return theory_course_id


@app.post(
    "/offerings",
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "Course ID does not exist, a slot is unknown or overlaps another slot, "
            "or a lab's theory class is missing, wrong or overlaps the lab",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Offering already exists for this course, faculty and slot",
        },
    },
)
def create_offering(offering: OfferingCreate, conn: DbConn) -> Offering:
    check_slots(conn, offering.slot_code.split("+"))
    theory_course_id = theory_course_for(conn, offering)
    row = conn.execute(
        """
        INSERT INTO offerings
            (course_id, faculty_name, slot_code, capacity, theory_course_id, theory_offering_id)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (course_id, faculty_name, slot_code) DO NOTHING
        RETURNING id, seats_taken
        """,
        (
            offering.course_id,
            offering.faculty_name,
            offering.slot_code,
            offering.capacity,
            theory_course_id,
            offering.theory_offering_id,
        ),
    ).fetchone()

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
            "description": "Student or offering does not exist, or theory and lab don't go together",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Offering is full, student already registered for this course, or a timetable clash",
        },
    },
)
def create_registration(registration: RegistrationCreate, conn: DbConn) -> Registration:
    unit = units.chosen_unit(
        conn, registration.offering_id, registration.lab_offering_id, repeating=registration.repeating
    )
    with conn.transaction():
        first, *labs = ledger.place(conn, registration.student_id, unit)
        # Checked after place, which keeps the student locked until this transaction ends: of two
        # requests for the two parts at the same moment, the second one sees what the first one took.
        if registration.repeating and units.holds_other_part(
            conn, registration.student_id, registration.offering_id
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Student already holds the other part of this course",
            )

    lab = None
    if labs:
        lab = LabRegistration(
            id=labs[0].registration_id,
            offering_id=labs[0].offering_id,
            course_id=labs[0].course_id,
        )
    return Registration(
        id=first.registration_id,
        student_id=registration.student_id,
        offering_id=first.offering_id,
        course_id=first.course_id,
        lab=lab,
    )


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
    # Shared with other drops, but no trade can run until this transaction commits: so the
    # registration can't move, and none of the student's requests can be in use.
    ledger.lock_trades(conn, shared=True)
    row = conn.execute(
        "SELECT student_id, offering_id FROM registrations WHERE id = %s", (registration_id,)
    ).fetchone()
    unit = row and units.held_unit(conn, *row)
    if not unit:
        raise ledger.RegistrationNotFound("Registration does not exist")
    student_id = row[0]

    # Theory and lab are dropped together, whichever one was named. registration_id is always in the
    # list, so if another drop of the unit gets there first, remove() refuses instead of finding nothing.
    ids = conn.execute(
        "SELECT id FROM registrations WHERE student_id = %s AND offering_id = ANY(%s)",
        (student_id, list(unit)),
    ).fetchall()
    ledger.remove(conn, [registration_id, *(id for (id,) in ids)])
    # The student's requests to give up this unit can never run now.
    conn.execute(
        """
        UPDATE swap_requests SET status = 'cancelled', updated_at = now()
        WHERE student_id = %s AND from_offering_id = ANY(%s) AND status = 'pending'
        """,
        (student_id, list(unit)),
    )


SELECT_SWAP_REQUEST = """
    SELECT id, student_id, from_offering_id, from_lab_offering_id, to_offering_id, to_lab_offering_id,
           idempotency_key, status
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


def replay(existing: SwapRequest, request: SwapRequestCreate, response: Response) -> SwapRequest:
    """Answer a retry: the same request gets the stored one back; a different one is refused."""
    if existing.model_dump(include=set(SwapRequestCreate.model_fields)) != request.model_dump():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Idempotency key was already used for a different swap request",
        )
    response.status_code = status.HTTP_200_OK
    return existing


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


@app.post(
    "/swap-requests",
    dependencies=TRADE_TURN,
    status_code=status.HTTP_201_CREATED,
    responses={
        status.HTTP_200_OK: {
            "model": SwapRequest,
            "description": "Retry: this idempotency key was already used; the stored request is returned",
        },
        status.HTTP_400_BAD_REQUEST: {
            "model": ErrorResponse,
            "description": "to_offering does not exist, what is wanted isn't a complete unit (theory with "
            "one of its labs, or a one-part course), or the student already holds it",
        },
        status.HTTP_409_CONFLICT: {
            "model": ErrorResponse,
            "description": "Student does not hold from_offering, already has a pending request "
            "from it, already holds the wanted course, to_offering clashes with their timetable, or "
            "the idempotency key was used for a different request",
        },
    },
)
def create_swap_request(
    swap: SwapRequestCreate, conn: DbConn, response: Response
) -> SwapRequest:
    # One transaction: if anything below fails, no request is saved and no registration moves.
    with conn.transaction():
        ledger.lock_trades(conn)

        # Check the key before validating. A retry must get the original answer back, even if
        # the swap has executed since and the student no longer holds from_offering.
        existing = swap_request_by_key(conn, swap.idempotency_key)
        if existing is not None:
            return replay(existing, swap, response)

        held = units.held_unit(conn, swap.student_id, swap.from_offering_id)
        if held is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Student is not registered in from_offering",
            )
        if held[0] != swap.from_offering_id:
            raise units.UnitError("Use the theory class as from_offering")

        try:
            wanted = units.wanted_unit(conn, held, swap.to_offering_id, swap.to_lab_offering_id)
        except ledger.UnknownOffering:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="to_offering does not exist",
            ) from None
        if wanted == held:
            raise units.UnitError("Student already holds what they want")

        from_lab_id = held[1] if len(held) == 2 else None
        row = (
            swap.student_id,
            swap.from_offering_id,
            from_lab_id,
            swap.to_offering_id,
            swap.to_lab_offering_id,
        )
        holds_course, clashes = conn.execute(
            f"""
            SELECT {HOLDS_WANTED_COURSE}, {CLASHES}
            FROM (VALUES (%s::bigint, %s::bigint, %s::bigint, %s::bigint, %s::bigint)) AS s
                (student_id, from_offering_id, from_lab_offering_id, to_offering_id, to_lab_offering_id)
            """,
            row,
        ).fetchone()
        if holds_course:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Student already holds the wanted course",
            )
        if clashes:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="to_offering clashes with the student's timetable",
            )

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
                    (*row, swap.idempotency_key),
                ).fetchone()[0]
        except psycopg.errors.UniqueViolation:
            # uq_swap_one_pending: one pending request per student per unit given up. (It can't be the
            # idempotency key: only one request is created at a time, and we have just looked it up.)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Student already has a pending swap request from this offering",
            ) from None

        execute_cycle(conn, SwapEdge(request_id, swap.student_id, held, wanted))
        return swap_request_by_id(conn, request_id)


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
    dependencies=TRADE_TURN,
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
    # Before reading the request: while we hold the lock, no circle can be using it.
    ledger.lock_trades(conn)
    found = swap_request_by_id(conn, swap_request_id)
    if found is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Swap request does not exist",
        )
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
