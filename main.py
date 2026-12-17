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

