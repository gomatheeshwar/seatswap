# SeatSwap

Standalone, open-source engine for atomic course-slot exchanges, modeled on VIT's FFCS add/drop process.
Problem it solves: two students agreeing to swap faculties can lose their seats to a third student, because
dropping and registering are separate operations. SeatSwap makes the swap atomic, including multi-party swaps.

## Direction (approved 2026-12-21, full doc: `docs/superpowers/specs/2026-12-21-project-direction-design.md`)

* Why: students who trade seats today ("have X, want Y" posts in WhatsApp groups) both drop and then re-grab, and
students refreshing popular faculties snipe the freed seat. SeatSwap is the proof that a registration system can make
trades atomic, so no seat is ever free. It is meant for the resume and as a pitch to VIT's Software Development Cell.
A matching app that replaces the WhatsApp posts is a later, separate phase.
* Never touch VTOP: atomicity needs control of the database, which only VIT has, and driving VTOP would mean handling
students' passwords.
* Deadline: completely ready by 2027-01-03. Dec 21-22 timetable clash checking; Dec 23-27 cross-course trades (short
design session first); Dec 28-30 Week 4 (Locust with a sniper scenario, README, `HOW_IT_WORKS.md`); Dec 31-Jan 3 buffer.
* Trades: four kinds (other faculty, other slot, other subject in the same slot, other subject and slot) are one
"hold X, want Y" model, and cycles may mix kinds. Theory and lab of a course move as one unit, and every part of the
gained unit is clash-checked against what the student keeps.
* Out of scope: a frontend (FastAPI `/docs` is the demo), credit limits, eligibility and prerequisites.

## Goals and constraints

* This is a resume project for fresher SDE roles. Engineering depth, tests, and measured results matter more than features.
* It is a standalone system. It does NOT connect to the real VTOP portal and must never ask for or handle real college credentials.
* Reusable: design the swap engine so any registration/booking system could plug into it, with FFCS as the example scenario.
* Keep scope tight. Backend first. Frontend (React), Redis, and slot-open notifications come later, only after the core works.

## Stack

Python, FastAPI, PostgreSQL 17, psycopg (raw SQL, no ORM), pytest, Locust (load testing).

## Environment

* Windows laptop, PowerShell. Local PostgreSQL 17, database name `seatswap`, user `postgres`.
* Database credentials live in a `.env` file that is never committed (listed in `.gitignore`). Never put passwords in code or docs.
* Repo is on GitHub. Git author email must be the GitHub no-reply address (private email pushes are rejected).

## Design decisions (see schema.sql)

* The database enforces invariants itself: `CHECK (seats\_taken <= capacity)` and `UNIQUE (student\_id, course\_id)`.
* A unit is what a student takes, drops or trades as one thing: `(theory, lab)`, or `(offering,)` for a one-part course or
a repeater. A swap request is an edge: "I hold unit X, I want unit Y", in any courses. Two-way swaps are cycles of
length 2. Multi-party swaps are found by cycle detection on pending requests, each student at most once per cycle.
* `swap\_requests.idempotency\_key` is unique, so a retried request is never applied twice.
* Swaps run in a single transaction. Locks are always taken in this order: the one trade lock, then the wanted course
(shared; only adding a lab course takes it exclusively), then offerings (lowest id first), then students (lowest id first), then registrations.
* `seats\_taken` is updated in the same transaction as the registration change.
* `schema.sql` holds only generic tables. VIT's timetable rows live in `seeds/vit_timetable.sql`, so another system
can load its own. `db.load_schema` loads both; tests and the verify skill use it.

## Plan

1. Week 1: schema loaded locally, basic endpoints (create student/course/offering, register, drop) with tests.
2. Week 2: two-way atomic swap, row-level locking, idempotency, concurrency tests with many threads.
3. Week 3: multi-party swaps via cycle detection, atomic execution or full rollback.
4. Week 4: Locust load tests with recorded numbers, README with architecture diagram, optional notifications.

## Status

As of 2026-12-25 (Weeks 1 to 4 done, plus the registration ledger, timetable clash checking and cross-course trades):

* Done: PostgreSQL 17 installed locally; `schema.sql` loaded into the `seatswap` database.
* Done: Python `.venv` with pinned `requirements.txt`. `db.py` opens connections from `.env` (PG\* variables);
`.env.example` shows the expected keys.
* Done: `POST /students`, `POST /courses`, `POST /offerings` in `main.py`. Request models share an `InputModel` base
(trim strings, reject empty strings and unknown fields); endpoints get a connection through the `DbConn` dependency.
* Done: `POST /registrations` (register) and `DELETE /registrations/{id}` (drop). Register takes a seat with
`UPDATE ... SET seats_taken = seats_taken + 1 WHERE seats_taken < capacity` and inserts the registration in the same
savepoint, so a failed insert gives the seat back. Drop takes the shared trade lock, so no trade can move the
registration meanwhile, then deletes it and gives the seat back.
* Done: 274 pytest tests passing. Each test runs inside a rolled-back transaction in a throwaway `seatswap_test` schema
(`tests/conftest.py`), so tests never touch real data.
* Pattern in use: let the database decide. Duplicates are caught with `ON CONFLICT ... DO NOTHING` (409), and
other constraint errors are caught inside a savepoint (`with conn.transaction():`) so the request's transaction survives.
* Done: concurrency tests (`tests/test_concurrency.py`). Each request gets its own connection on committed data in a
throwaway `seatswap_concurrency` schema. 50 threads race to register (checked against a deliberately broken version,
which it caught). 20 threads drop the same registration, with the timing forced by holding the offering's row lock;
this reproduced a 500 on simultaneous drops, now fixed.
* Done: atomic swaps, two-way and multi-party. `POST /swap-requests` takes the trade lock, checks the
idempotency key, validates, and inserts the request. Then `cycles.find_cycle` (pure Python, unit-tested without a database) finds the shortest cycle of pending requests that includes the
new one, at most 5 students (`MAX_CYCLE_LENGTH`), oldest requests first among equally short ones. Every student in the
cycle moves in the same transaction, so all move or none do; `seats_taken` never changes, so no seat is ever free
and full offerings can swap. A two-way swap is a cycle of length 2. `GET /swap-requests/{id}` reads a request. A partial unique index allows one pending request per student
per offering given up.
* Done: swap concurrency tests: a swap of two full offerings while 20 outsiders try to register (all get 409); 10 vs 10
opposite requests all executed; one request sent 20 times at once applies once. Without the offering locks, the
10-vs-10 test failed on every run (500s from double-claimed requests).
* Done: multi-party concurrency tests: 30 requests forming 10 three-way cycles sent at once all execute (with only
the two-offering locks of Week 2 it failed 3 of 3 runs, 2 to 7 requests getting 500s); 30 outsiders can't get a seat
during a three-way swap. A forced-timing test reproduced a drop that waited while a swap moved the registration and
gave the seat back to the wrong offering (wrong counts, so overbooking became possible); now fixed.
* Done: `POST /swap-requests/{id}/cancel` (pending -> cancelled; a repeat cancel returns the same answer; executed or
expired -> 409). It takes the trade lock, like creating a request, before reading the request.
Without the lock, the cancel-vs-swap race test failed 3 of 5 runs (500s, and a student told "cancelled" who had been
moved). A drop cancels the student's pending requests from that offering in the same transaction, so for dropped
units expiry is only a safety net. A failure mid-swap is tested to roll every move back (forced with monkeypatch; fails if the transaction is
removed). Register racing a drop of the last seat is tested.
* Done: registration ledger (`ledger.py`, see `GLOSSARY.md`): the only code that writes registrations, their meetings or
`seats_taken`. `place` (register), `remove` (drop, under the shared trade lock) and `rotate` (a swap; refuses unbalanced
moves or a student listed twice). It knows nothing about HTTP or swap requests: it raises `LedgerError` subclasses,
which one exception handler in `main.py` maps to 400/404/409, and the drop route cancels swap requests through `trading.py`.
Tested directly in `tests/test_ledger.py`. The `verify-seatswap` skill (`.claude/skills/`) drives a real server on a
throwaway schema to prove features end to end.
* Done: timetable clash checking (`docs/HOW_IT_WORKS.md` section 6.5). `slot_meetings` holds the VIT timetable, the
ledger copies each registration's class times into `registration_meetings`, and a btree_gist exclusion constraint there
refuses overlaps (`ledger.Clash`, 409). `POST /offerings` checks slot codes. A swap request into a clash gets 409;
`expire_unusable` expires requests in a found cycle that clash since; a clash that appears mid-swap moves nobody, and the search
runs again without that request. `place` and `rotate` also lock the student rows, lowest id first, after the offering locks: with
the constraint alone, 22 of 2,031 simultaneous registers for one student deadlocked (500); with the lock, 0 of 4,000.
Without the constraint, 10 clashing courses registered at once all succeed, so the race test does catch it.
* Done: the dev database was reloaded with the cross-course schema and the VIT timetable on 2026-12-25. After a later schema change
it must be reloaded again (drops dev data: confirm with the author first).
* Done: cross-course trades, with theory and lab moving together (`docs/HOW_IT_WORKS.md` section 7; design in
`docs/superpowers/specs/2026-12-23-cross-course-trades-design.md`). A lab course names its theory course and a lab its
theory class. `units.py` holds the theory/lab rules; the ledger only moves tuples of offerings. Register takes
`lab_offering_id` and `repeating` (a repeater takes one part, and trades only for the same part of the same course); a drop
of either part drops both. A trade into another course makes a new registration id, so a late drop gets a 404.
* Done: one trade lock for the whole system (`ledger.lock_trades`, an advisory lock keyed per schema): exclusive for
creating and cancelling requests, shared for drops, not taken by registers. With it patched out, both opposite-request
tests failed 3 of 3 runs (2 to 6 of 20 requests got 500s).
* Fixed in review: a move refused mid-swap used to end the search, so two requests that complete each other could both stay
pending for good; and a lab course added after students held the theory left them with half a course (now 409).
* Done: Week 4 load tests (`loadtest/`, `docs/HOW_IT_WORKS.md` section 8.5; Locust is only in `loadtest/requirements.txt`).
40 pairs trading under attack: SeatSwap 40 of 40 trades, 0 seats sniped; by hand with a 1 s wait, 0 of 40, 79 sniped. About 225
trade requests per second, 90 with 2,000 pending (final rerun 2026-12-25 on a quiet laptop; an earlier run, with other programs
open, gave 125 and 50, so the code didn't get faster). Run it with
`loadtest\run.py sniper|speed|registers`, one at a time and with no other heavy program running.
* Done: the load test found 500s (one new connection per request) and registers stuck behind waiting trades. Now a pool of 30
connections (`db.make_pool`) with waiting lines in front (`db.Slots`: 30 requests, of which 4 trades). A pool without them hangs.
* Done: `execute_cycle` searches first and checks only the requests in the cycle found (`expire_unusable`), so a stale request
elsewhere stays `pending` until a cycle would use it.
* Fixed in the full review of 2026-12-25: a lab course added while a student was taking its theory could leave them with half a
course (now the course row is locked); unstorable text or capacity gave a 500 (now 422); a database outage gave a 500 after
30 s and could outlast the outage by minutes (now a 503 after 10 s); verify.py cleanup could stop a program that reused a pid.
* Done: trade logic moved from `main.py` to `trading.py` (`ask`, `read`, `cancel`, `cancel_for_dropped_unit`), with no change in
behaviour. It is the only code that writes `swap_requests`, knows nothing about HTTP, and raises `TradeError` subclasses, which
`main.py` maps to 400/404/409.
* Next: buffer until Jan 3: final review, and the author walks through every decision.

## Working with the author

* The author is a beginner with Git, the terminal, and backend development. Give exact commands for Windows PowerShell,
one small step at a time, and explain why each step matters.
* Claude writes the code and explains each change as it goes (what it does, why, and the concept behind it). The author
first tried typing code from Claude's guidance and found it too hard at this stage. For the core logic (swap execution,
locking, cycle detection), still explain the design well enough that the author can defend every decision in interviews.
* Point out mistakes and weak design honestly, and keep scope from growing.
* SyncMesh (an offline sync library) is a separate, later project. Do not mix it into this repo.

## Rules for every task
- Run pytest before saying a task is done, and show me the results.
- Never weaken, skip, or delete a test to make it pass.
- Keep changes small and touch only the files the task needs. Ask before adding dependencies.
- Never read or print .env or passwords.
- After each task, explain what you did in beginner terms, then give the key idea a check question would test,
  with its answer (don't quiz me).
- Update the Status section when a milestone is finished.

