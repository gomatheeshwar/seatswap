# Catalogue setup

A client creates the things registration needs: students, courses, and offerings (a course taught by one faculty in one
slot, with a seat capacity). Each is refused when it duplicates an existing one or when a field is missing, empty or not
allowed.

## Sub-features

- `catalog-student` creates a student; surrounding spaces in fields are trimmed.
- `catalog-student-duplicate` refuses a second student with the same reg_no.
- `catalog-student-invalid` refuses an empty or missing field.
- `catalog-course` creates a course; refuses a duplicate code.
- `catalog-offering` creates an offering with `seats_taken` 0.
- `catalog-offering-refusals` refuses an unknown course, a duplicate (course, faculty, slot), and a client-set `seats_taken`.

## How to get to it (user POV)

- `POST /students` with `{reg_no, name}`.
- `POST /courses` with `{code, title}`.
- `POST /offerings` with `{course_id, faculty_name, slot_code, capacity}`.
- Lab courses and labs also name their theory: see [units-and-trades.md](./units-and-trades.md).
- The same routes from the "Try it out" forms at `<base url>/docs`.

## Driving it with verify.py

Preconditions:

- A fresh run that passes `verify.py doctor`.

- **Create student.** Run `verify.py call POST /students reg_no=21BCE0001 "name=  Asha  " --label catalog-student`.
  `HTTP 201`; the body is `{"reg_no": "21BCE0001", "name": "Asha", "id": <asha>}` with the spaces trimmed.
- **Duplicate reg_no.** Run `verify.py call POST /students reg_no=21BCE0001 name=Sam --label catalog-student-duplicate`.
  `HTTP 409`, detail `Registration number already exists`.
- **Empty name.** Run `verify.py call POST /students reg_no=21BCE0002 "name=   " --label catalog-student-invalid`.
  `HTTP 422`.
- **Students stored.** Run
  `verify.py db "SELECT reg_no, name FROM students WHERE reg_no <> '__VERIFY__' ORDER BY id" --label catalog-student-rows`.
  Exactly one row: `21BCE0001`, `Asha` (not `Sam`).
- **Create course.** Run `verify.py call POST /courses code=CS101 title=Python --label catalog-course`. `HTTP 201` with
  `id` `<course>`. Repeat the same command with `--label catalog-course-duplicate`: `HTTP 409`, detail
  `Course code already exists`.
- **Create offering.** Run
  `verify.py call POST /offerings course_id:=<course> "faculty_name=Dr. Rao" slot_code=A1 capacity:=1 --label catalog-offering`.
  `HTTP 201`; the body has `seats_taken` `0`.
- **Unknown course.** Run
  `verify.py call POST /offerings course_id:=999999 "faculty_name=Dr. Rao" slot_code=A1 capacity:=1 --label catalog-offering-unknown-course`.
  `HTTP 400`, detail `Course ID does not exist`.
- **Duplicate offering.** Repeat the create-offering command with `capacity:=10` and
  `--label catalog-offering-duplicate`. `HTTP 409`, detail `Offering already exists for this course, faculty and slot`.
- **Client-set seats_taken.** Run
  `verify.py call POST /offerings course_id:=<course> "faculty_name=Dr. Iyer" slot_code=A1 capacity:=1 seats_taken:=1 --label catalog-offering-seats-field`.
  `HTTP 422`.
- **Proof.** Run
  `verify.py db "SELECT course_id, faculty_name, slot_code, capacity, seats_taken FROM offerings WHERE slot_code <> '__VERIFY__'" --label catalog-offering-rows`.
  Exactly one row: `<course>`, `Dr. Rao`, `A1`, capacity `1`, seats_taken `0`.

## Gotchas

- There are no GET routes for students, courses or offerings. The second view is always `verify.py db`.
- The sentinel adds one student, one course and two offerings. Filter `__VERIFY__` out of counts and listings.
- `capacity=1` (no colon) sends the string `"1"`. Pydantic accepts that, so the request still passes; type ids and
  numbers with `:=` anyway, so the evidence shows the JSON a real client would send.
- Two offerings of the same course in the same slot with different faculty are allowed (FFCS has these). Only the full
  (course, faculty, slot) triple must be unique.
