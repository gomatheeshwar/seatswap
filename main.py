from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from db import get_connection

app = FastAPI(title="SeatSwap")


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

    found = conn.execute(
        "SELECT offering_id FROM registrations WHERE id = %s", (registration_id,)
    ).fetchone()
    if found is None:
        raise not_found

    # Giving the seat back and deleting the registration succeed or fail together.
    with conn.transaction():
        # Lock the offering row first, the same order create_registration uses,
        # so a register and a drop can never wait on each other in a circle (deadlock).
        conn.execute("SELECT 1 FROM offerings WHERE id = %s FOR UPDATE", (found[0],))
        deleted = conn.execute(
            "DELETE FROM registrations WHERE id = %s RETURNING id", (registration_id,)
        ).fetchone()
        if deleted is None:
            # Another request dropped it while we waited for the lock.
            raise not_found
        # Give the seat back only now that we know this request removed the registration.
        # Doing it before the DELETE pushed seats_taken below 0 when two drops raced.
        conn.execute(
            "UPDATE offerings SET seats_taken = seats_taken - 1 WHERE id = %s",
            (found[0],),
        )

