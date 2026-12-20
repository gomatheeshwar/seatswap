# Cancel a swap request

A student withdraws a pending swap request. A cancelled request is never used in a swap, cancelling twice gives the same
answer, and a request that has already been executed can't be cancelled. Dropping a registration cancels the student's
pending requests from that offering.

## Sub-features

- `cancel-pending` cancels a pending request (200, `cancelled`).
- `cancel-repeat` returns the same answer for a second cancel.
- `cancel-not-matched` leaves a cancelled request out of every later swap.
- `cancel-executed` refuses to cancel an executed request (409).
- `cancel-unknown` returns 404 for an unknown id.
- `cancel-by-drop` cancels the student's pending request from an offering when they drop it.

## How to get to it (user POV)

- `POST /swap-requests/{id}/cancel`.
- `DELETE /registrations/{id}` (cancels as a side effect).
- `GET /swap-requests/{id}` to read the result.

## Driving it with verify.py

Preconditions:

- A fresh run that passes `verify.py doctor`.
- Set up: students `<asha>` (`reg_no=21BCE0001 name=Asha`) and `<ravi>` (`reg_no=21BCE0002 name=Ravi`); course
  `<course>` (`code=CS101 title=Python`); offerings `<x>` (`"faculty_name=Dr. Rao" slot_code=A1 capacity:=1`) and `<y>`
  (`"faculty_name=Dr. Iyer" slot_code=A1 capacity:=1`); Asha registered in `<x>` (registration id `<asha-reg>`) and Ravi
  in `<y>`.

- **Cancel.** Create
  `verify.py call POST /swap-requests student_id:=<asha> from_offering_id:=<x> to_offering_id:=<y> idempotency_key=asha-1`
  (`201`, `pending`, `id` `<asha-1>`). Run `verify.py call POST /swap-requests/<asha-1>/cancel --label cancel-pending`.
  `HTTP 200`, the same request with `status` `cancelled`.
- **Repeat.** Re-run the cancel with `--label cancel-repeat`. `HTTP 200`, identical body.
- **Not matched.** Run
  `verify.py call POST /swap-requests student_id:=<ravi> from_offering_id:=<y> to_offering_id:=<x> idempotency_key=ravi-1 --label cancel-not-matched`.
  `HTTP 201`, `status` `pending` (id `<ravi-1>`). Then
  `verify.py db "SELECT student_id, offering_id FROM registrations ORDER BY student_id" --label cancel-not-matched-rows`:
  Asha still in `<x>`, Ravi in `<y>`.
- **Executed can't be cancelled.** Run
  `verify.py call POST /swap-requests student_id:=<asha> from_offering_id:=<x> to_offering_id:=<y> idempotency_key=asha-2 --label cancel-executed-setup`.
  `HTTP 201`, `executed` (it matches Ravi's), `id` `<asha-2>`. Run
  `verify.py call POST /swap-requests/<asha-2>/cancel --label cancel-executed`. `HTTP 409`,
  `Swap request was already executed`. Then `verify.py call GET /swap-requests/<asha-2> --label cancel-executed-status`:
  still `executed`.
- **Unknown.** Run `verify.py call POST /swap-requests/999999/cancel --label cancel-unknown`. `HTTP 404`,
  `Swap request does not exist`.
- **Drop cancels.** Asha now holds `<y>`. Run
  `verify.py call POST /swap-requests student_id:=<asha> from_offering_id:=<y> to_offering_id:=<x> idempotency_key=asha-3`
  (`201`, `pending`, id `<asha-3>`). Run `verify.py call DELETE /registrations/<asha-reg> --label cancel-by-drop`
  (`HTTP 204`), then `verify.py call GET /swap-requests/<asha-3> --label cancel-by-drop-status`: `status` `cancelled`.
- **Proof.** Run
  `verify.py db "SELECT id, student_id, status FROM swap_requests WHERE idempotency_key NOT LIKE 'verify-sentinel-%' ORDER BY id" --label cancel-rows`.
  `asha-1` cancelled, `ravi-1` and `asha-2` executed, `asha-3` cancelled.

## Gotchas

- Cancelling an `expired` request is also refused with 409 (`already expired`). Normal routes don't produce expired
  requests, since drop cancels instead, so this recipe does not drive it.
- A cancel and a swap that would use the same request can race. Only `tests/test_concurrency.py` proves that exactly one
  wins.
- The sentinel request is already `cancelled`; exclude it from status counts.
- `<asha-reg>` is the registration id from Asha's first register. A swap moves the registration but keeps its id.
