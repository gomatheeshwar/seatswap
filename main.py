import re
from contextlib import asynccontextmanager
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

import ledger
import trading
import units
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

# The same for the refusals of trading.
TRADE_ERROR_STATUS = {
    trading.UnknownWantedOffering: status.HTTP_400_BAD_REQUEST,
    trading.RequestNotFound: status.HTTP_404_NOT_FOUND,
    trading.TradeConflict: status.HTTP_409_CONFLICT,
}


@app.exception_handler(ledger.LedgerError)
async def ledger_error(request: Request, error: ledger.LedgerError) -> JSONResponse:
    # The request's transaction has already rolled back: FastAPI passes the error through
    # get_db before it reaches this handler.
    return JSONResponse(status_code=LEDGER_ERROR_STATUS[type(error)], content={"detail": str(error)})


@app.exception_handler(trading.TradeError)
async def trade_error(request: Request, error: trading.TradeError) -> JSONResponse:
    return JSONResponse(status_code=TRADE_ERROR_STATUS[type(error)], content={"detail": str(error)})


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
    trading.cancel_for_dropped_unit(conn, student_id, unit)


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
    request, is_new = trading.ask(conn, **swap.model_dump())
    if not is_new:
        response.status_code = status.HTTP_200_OK
    return SwapRequest(**request._asdict())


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
    return SwapRequest(**trading.read(conn, swap_request_id)._asdict())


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
    return SwapRequest(**trading.cancel(conn, swap_request_id)._asdict())
