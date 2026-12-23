# Swap requests

A student who holds one offering asks for another, of the same course or of another one (theory with lab:
[units-and-trades.md](./units-and-trades.md)). The request waits as
`pending` until other pending requests form a cycle with it: two students who want each other's offering (two-way), or
up to five students around a ring. Then everyone in the cycle moves at once and every request in it becomes `executed`.
No seat is ever freed, so swaps work between full offerings and outsiders can't take a seat. Retrying a request with the
same idempotency key never applies it twice.

## Sub-features

- `swap-pending` creates a request that waits as `pending` when nothing matches.
- `swap-two-way` executes two opposite requests between two full offerings.
- `swap-retry` returns the stored request (200) for a repeat with the same key and body, and moves nobody.
- `swap-key-reuse` refuses the same key with a different body (409).
- `swap-three-way` executes a cycle of three requests between three full offerings.
- `swap-validation` refuses: not holding from_offering (409), to_offering unknown (400), from = to (422), a second pending
  request from the same offering (409), a course the student already holds (409).

## How to get to it (user POV)

- `POST /swap-requests` with `{student_id, from_offering_id, to_offering_id, idempotency_key}`.
- `GET /swap-requests/{id}` to read a request's current status.

## Driving it with verify.py

Preconditions:

- A fresh run that passes `verify.py doctor`.
- Set up with the catalogue and registration routes:
  - students `<asha>`, `<ravi>`, `<meera>`: `verify.py call POST /students reg_no=21BCE0001 name=Asha`, then
    `reg_no=21BCE0002 name=Ravi`, then `reg_no=21BCE0003 name=Meera`;
  - course `<course>`: `verify.py call POST /courses code=CS101 title=Python`;
  - three offerings of it, each `capacity:=1`, slot `A1`: `"faculty_name=Dr. Rao"` → `<x>`, `"faculty_name=Dr. Iyer"` →
    `<y>`, `"faculty_name=Dr. Khan"` → `<z>`;
  - a second course `<other>` (`code=MA101 title=Maths`) with one offering `<w>` (`"faculty_name=Dr. Rao" slot_code=B1 capacity:=1`);
  - registrations: Asha in `<x>`, Ravi in `<y>`, each `HTTP 201`. Both offerings are now full.

- **Pending.** Run
  `verify.py call POST /swap-requests student_id:=<asha> from_offering_id:=<x> to_offering_id:=<y> idempotency_key=asha-1 --label swap-pending`.
  `HTTP 201`, `status` `pending`, `id` `<asha-1>`.
- **Validation.** Each of these returns the status shown, and nothing is stored:
  - `verify.py call POST /swap-requests student_id:=<meera> from_offering_id:=<x> to_offering_id:=<y> idempotency_key=m-0 --label swap-validation-not-holding`
    → `409`, `Student is not registered in from_offering`;
  - `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<y> to_offering_id:=999999 idempotency_key=r-0 --label swap-validation-unknown-to`
    → `400`, `to_offering does not exist`;
  - `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<y> to_offering_id:=<y> idempotency_key=r-0 --label swap-validation-same`
    → `422`;
  - `verify.py call POST /swap-requests student_id:=<asha> from_offering_id:=<x> to_offering_id:=<z> idempotency_key=asha-x --label swap-validation-second-pending`
    → `409`, `Student already has a pending swap request from this offering`;
  - register Meera in `<w>` (`HTTP 201`), then
    `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<y> to_offering_id:=<w> idempotency_key=r-0 --label swap-other-course`
    is accepted (`201`, `pending`). Cancel it with `verify.py call POST /swap-requests/<its id>/cancel`, or it blocks Ravi's
    next request from `<y>`.
- **Two-way.** Run
  `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<y> to_offering_id:=<x> idempotency_key=ravi-1 --label swap-two-way-ravi-closes`.
  `HTTP 201`, `status` `executed`. Then `verify.py call GET /swap-requests/<asha-1> --label swap-two-way-asha-status`:
  `status` `executed`.
- **Two-way proof.** Run
  `verify.py db "SELECT r.student_id, r.offering_id, o.seats_taken FROM registrations r JOIN offerings o ON o.id = r.offering_id ORDER BY r.student_id" --label swap-two-way-rows`.
  Asha is in `<y>`, Ravi in `<x>`, both seats_taken `1`.
- **Retry.** Re-run the exact Pending command with `--label swap-retry`. `HTTP 200`, the same `id` `<asha-1>`, `status`
  `executed`. Re-run the two-way proof query with `--label swap-retry-rows`: unchanged (nobody swapped back).
- **Key reuse.** Run
  `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<x> to_offering_id:=<y> idempotency_key=asha-1 --label swap-key-reuse`.
  `HTTP 409`, `Idempotency key was already used for a different swap request`.
- **Three-way.** Register Meera in `<z>`
  (`verify.py call POST /registrations student_id:=<meera> offering_id:=<z>`, `HTTP 201`). Now Asha holds `<y>`, Ravi
  `<x>`, Meera `<z>`, all full. Run, in order:
  - `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<x> to_offering_id:=<z> idempotency_key=ravi-2 --label swap-three-way-1`
    → `201`, `pending`, `id` `<ravi-2>`;
  - `verify.py call POST /swap-requests student_id:=<meera> from_offering_id:=<z> to_offering_id:=<y> idempotency_key=meera-1 --label swap-three-way-2`
    → `201`, `pending`, `id` `<meera-1>`;
  - `verify.py call POST /swap-requests student_id:=<asha> from_offering_id:=<y> to_offering_id:=<x> idempotency_key=asha-2 --label swap-three-way-3`
    → `201`, `executed`.
- **Three-way proof.** `verify.py call GET /swap-requests/<ravi-2> --label swap-three-way-ravi-status` and
  `verify.py call GET /swap-requests/<meera-1> --label swap-three-way-meera-status` both show `executed`. Re-run the
  two-way proof query with `--label swap-three-way-rows`: Asha in `<x>`, Ravi in `<z>`, Meera in `<y>`, every
  seats_taken `1`.

## Gotchas

- A refused request can still use up an id (a refused insert still advances the id sequence), so the request after
  the validation step is not `<asha-1> + 1`. Read every id from its response.
- The creating response is only a snapshot. A `pending` request can be executed by a later request; prove final state with
  `GET`.
- Idempotency keys are unique across the whole system, not per student or per course. Use new keys in every recipe step
  that is not meant to be a retry.
- A retry is checked before validation, so it returns the stored request even after the student has moved or dropped.
  That is intended, not a stale-data bug.
- Only one pending request per student per offering given up. A cancelled, executed or expired request does not block a
  new one.
- Cycles longer than five students are left pending on purpose. Don't treat a pending sixth ring member as a failure.
- Students and seats are never freed during a swap, so `seats_taken` must not change at any point. If it does, that is
  the bug.
