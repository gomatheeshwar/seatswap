from typing import Annotated

import psycopg
from fastapi import Depends, FastAPI, HTTPException, status
from pydantic import BaseModel, ConfigDict

from db import get_connection

app = FastAPI(title="SeatSwap")


class StudentCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1, extra="forbid")

    reg_no: str
    name: str


class Student(StudentCreate):
    id: int
    
class CourseCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1, extra="forbid")

    code: str
    title: str

class Course(CourseCreate):
    id: int

class ErrorResponse(BaseModel):
    detail: str


def get_db():
    with get_connection() as conn:
        yield conn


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
def create_student(
    student: StudentCreate,
    conn: Annotated[psycopg.Connection, Depends(get_db, scope="function")],
) -> Student:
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

def create_course(
    course: CourseCreate,
    conn: Annotated[psycopg.Connection, Depends(get_db, scope="function")],
) -> Course:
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

