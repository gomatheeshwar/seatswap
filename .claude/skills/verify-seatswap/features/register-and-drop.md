# Register and drop

A student registers for an offering, which takes one of its seats, and later drops it, which gives the seat back. A
student holds at most one offering per course. A full offering refuses new students. Drop also cancels the student's
pending swap requests from that offering (proved in [cancel.md](./cancel.md)).

## Sub-features

- `reg-take-seat` registers a student and increments `seats_taken`.
- `reg-full` refuses a student when the offering is full.
- `reg-same-course` refuses a second offering of a course the student already holds, without leaking a seat.
- `reg-unknown` refuses an unknown student or offering.
- `drop-frees-seat` drops a registration and decrements `seats_taken`.
- `drop-twice` refuses a second drop of the same registration with 404 and frees only one seat.

## How to get to it (user POV)

- `POST /registrations` with `{student_id, offering_id}`.
- `DELETE /registrations/{registration_id}`.

## Driving it with verify.py

Preconditions:

- A fresh run that passes `verify.py doctor`.
- Set up with the catalogue routes (see [catalog.md](./catalog.md)):
  - students: `verify.py call POST /students reg_no=21BCE0001 name=Asha` → `<asha>`, and
    `verify.py call POST /students reg_no=21BCE0002 name=Ravi` → `<ravi>`;
  - course: `verify.py call POST /courses code=CS101 title=Python` → `<course>`;
  - offerings: `verify.py call POST /offerings course_id:=<course> "faculty_name=Dr. Rao" slot_code=A1 capacity:=1` → `<x>`,
    and the same with `"faculty_name=Dr. Iyer"` and `capacity:=5` → `<y>`.

- **Take a seat.** Run
  `verify.py call POST /registrations student_id:=<asha> offering_id:=<x> --label reg-take-seat`. `HTTP 201`; the body
  has `id` `<asha-reg>` and `course_id` `<course>`.
- **Full offering.** Run
  `verify.py call POST /registrations student_id:=<ravi> offering_id:=<x> --label reg-full`. `HTTP 409`, detail
  `Offering is full`.
- **Same course twice.** Run
  `verify.py call POST /registrations student_id:=<asha> offering_id:=<y> --label reg-same-course`. `HTTP 409`, detail
  `Student is already registered for this course`.
- **Unknown student and offering.** Run
  `verify.py call POST /registrations student_id:=999999 offering_id:=<y> --label reg-unknown-student` (`HTTP 400`,
  `Student does not exist`) and
  `verify.py call POST /registrations student_id:=<ravi> offering_id:=999999 --label reg-unknown-offering` (`HTTP 400`,
  `Offering does not exist`).
- **Seats after register.** Run
  `verify.py db "SELECT id, capacity, seats_taken FROM offerings WHERE id IN (<x>, <y>) ORDER BY id" --label reg-seats`.
  `<x>` has seats_taken `1`; `<y>` has `0`, so the refused same-course and unknown-student attempts gave their seat back.
- **Drop.** Run `verify.py call DELETE /registrations/<asha-reg> --label drop-frees-seat`. `HTTP 204` with no body.
- **Drop again.** Repeat with `--label drop-twice`. `HTTP 404`, detail `Registration does not exist`.
- **Proof.** Run
  `verify.py db "SELECT o.id, o.seats_taken, count(r.id) AS registered FROM offerings o LEFT JOIN registrations r ON r.offering_id = o.id WHERE o.id IN (<x>, <y>) GROUP BY o.id ORDER BY o.id" --label drop-seats`.
  Both offerings have seats_taken `0` and registered `0`. Then
  `verify.py call POST /registrations student_id:=<ravi> offering_id:=<x> --label drop-seat-reusable` returns `HTTP 201`:
  the freed seat really is free.

## Gotchas

- Capacity `0` is allowed and makes the offering permanently full (`409 Offering is full`).
- `course_id` is not a request field: the server derives it from the offering. Sending it returns `422`.
- A refused register can briefly take a seat inside its transaction; the proof that it gave it back is `seats_taken`
  afterwards, not the refusal alone.
- Registration ids survive swaps within a course: drop by id still works after one. A trade into another course makes a new
  registration with a new id, and the old id gives `404`.
