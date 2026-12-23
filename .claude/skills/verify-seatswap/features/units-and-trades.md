# Theory and lab, and trades across courses

A course may have a theory part and a lab part. A fresh student takes a theory class together with one of its labs, and
dropping either part drops both. A repeater takes only the part they failed. A student can trade what they hold for a seat
in any other course: theory and lab move together, nobody's seat is ever free, and everyone in the circle moves at once.

## Sub-features

- `unit-links` ties a lab course to its theory course, and a lab to its theory class.
- `unit-register` takes a theory seat and a lab seat together; refuses either part alone.
- `unit-repeater` takes one part with `repeating` set.
- `trade-units` trades theory and lab for a one-part course, all full.
- `trade-old-id` gives 404 for the registration id the student had before a trade into another course.
- `unit-drop` drops both parts when either is named.

## How to get to it (user POV)

- `POST /courses` with `theory_course_id`, and `POST /offerings` with `theory_offering_id`, for labs only.
- `POST /registrations` with `{student_id, offering_id, lab_offering_id}` or `{student_id, offering_id, repeating}`.
- `POST /swap-requests` with `to_lab_offering_id` when the wanted course has a lab.
- `DELETE /registrations/{registration_id}` with the id of either part.

## Driving it with verify.py

Preconditions:

- A fresh run that passes `verify.py doctor`.
- Students `<asha>`, `<ravi>` and `<meera>` (see [catalog.md](./catalog.md)).

- **Links.** Run, reading each id from its response:
  - `verify.py call POST /courses code=BCSE303L "title=Operating Systems" --label unit-theory-course` → `<theory-course>`;
  - `verify.py call POST /courses code=BCSE303P "title=OS Lab" theory_course_id:=<theory-course> --label unit-lab-course` → `<lab-course>`;
  - `verify.py call POST /courses code=BENG102P "title=Report Writing" --label unit-one-part-course` → `<beng-course>`;
  - `verify.py call POST /offerings course_id:=<theory-course> "faculty_name=Dr. P" slot_code=B1+TB1 capacity:=1 --label unit-theory` → `<theory>`;
  - `verify.py call POST /offerings course_id:=<lab-course> "faculty_name=Dr. P" slot_code=L39+L40 capacity:=1 theory_offering_id:=<theory> --label unit-lab` → `<lab>`;
  - `verify.py call POST /offerings course_id:=<beng-course> "faculty_name=Dr. E" slot_code=C1 capacity:=1 --label unit-one-part` → `<beng>`.
- **One part alone.** `verify.py call POST /registrations student_id:=<asha> offering_id:=<theory> --label unit-theory-alone` →
  `400`, `Choose a lab for this theory class`. The same with `offering_id:=<lab>` → `400`, `Choose the theory class first`.
- **Register both.** Run
  `verify.py call POST /registrations student_id:=<asha> offering_id:=<theory> lab_offering_id:=<lab> --label unit-register`.
  `HTTP 201`; `id` is `<asha-reg>` and `lab` holds the lab's registration. Register Ravi in `<beng>` the same way, without a lab.
- **Full for a repeater too.** `verify.py call POST /registrations student_id:=<meera> offering_id:=<lab> repeating:=true --label unit-repeater-full`
  → `409`, `Offering is full`: repeaters use the class's normal seats.
- **Trade.** Run, in order:
  - `verify.py call POST /swap-requests student_id:=<asha> from_offering_id:=<theory> to_offering_id:=<beng> idempotency_key=asha-1 --label trade-pending`
    → `201`, `pending`, `from_lab_offering_id` `<lab>`, `id` `<asha-1>`;
  - `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<beng> to_offering_id:=<theory> to_lab_offering_id:=<lab> idempotency_key=ravi-1 --label trade-closes`
    → `201`, `executed`;
  - `verify.py call GET /swap-requests/<asha-1> --label trade-asha-status` → `executed`.
- **Trade proof.** Run
  `verify.py db "SELECT o.id, o.seats_taken, r.id AS registration, r.student_id FROM offerings o LEFT JOIN registrations r ON r.offering_id = o.id WHERE o.slot_code <> '__VERIFY__' ORDER BY o.id" --label trade-rows`.
  Ravi is in `<theory>` and `<lab>`, Asha in `<beng>`, every seats_taken `1`. `<ravi-lab-reg>` is the registration in `<lab>`.
- **Old id.** `verify.py call DELETE /registrations/<asha-reg> --label trade-old-id` → `404`. Asha keeps `<beng>`.
- **Drop by the lab.** `verify.py call DELETE /registrations/<ravi-lab-reg> --label unit-drop` → `204`. Re-run the proof
  query with `--label unit-drop-rows`: `<theory>` and `<lab>` both have seats_taken `0`.
- **Repeater.** `verify.py call POST /registrations student_id:=<meera> offering_id:=<lab> repeating:=true --label unit-repeater`
  → `201`, `lab` `null`; only `<lab>` gains a seat.

## Gotchas

- `from_offering_id` is always the theory class for a student who holds both parts. Naming the lab gives `400`.
- Both parts must match for a circle: a request for the theory class with another lab stays `pending`.
- A repeater can only trade for the same part of the same course; anything else is `400`.
- `repeating` is trusted. SeatSwap doesn't know anyone's results.
