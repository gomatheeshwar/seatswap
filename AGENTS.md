# SeatSwap

Standalone, open-source engine for atomic course-slot exchanges, modeled on VIT's FFCS add/drop process.
Problem it solves: two students agreeing to swap faculties can lose their seats to a third student, because
dropping and registering are separate operations. SeatSwap makes the swap atomic, including multi-party swaps.

## Goals and constraints

* This is a resume project for fresher SDE roles. Engineering depth, tests, and measured results matter more than features.
* It is a standalone system. It does NOT connect to the real VTOP portal and must never ask for or handle real college credentials.
* Reusable: design the swap engine so any registration/booking system could plug into it, with FFCS as the example scenario.
* Keep scope tight. Backend first. Frontend (React), Redis, and slot-open notifications come later, only after the core works.

## Stack

Python, FastAPI, PostgreSQL 17, psycopg or SQLAlchemy, pytest, Locust (load testing).

## Environment

* Windows laptop, PowerShell. Local PostgreSQL 17, database name `seatswap`, user `postgres`.
* Database credentials live in a `.env` file that is never committed (listed in `.gitignore`). Never put passwords in code or docs.
* Repo is on GitHub. Git author email must be the GitHub no-reply address (private email pushes are rejected).

## Design decisions (see schema.sql)

* The database enforces invariants itself: `CHECK (seats\_taken <= capacity)` and `UNIQUE (student\_id, course\_id)`.
* A swap request is an edge: "I hold offering X, I want offering Y" (same course). Two-way swaps are cycles of length 2,
three-way swaps are cycles of length 3. Multi-party swaps are found by cycle detection on pending requests.
* `swap\_requests.idempotency\_key` is unique, so a retried request is never applied twice.
* Swaps run in a single transaction. Use row-level locks taken in a consistent order to avoid deadlocks.
* `seats\_taken` is updated in the same transaction as the registration change.

## Plan

1. Week 1: schema loaded locally, basic endpoints (create student/course/offering, register, drop) with tests.
2. Week 2: two-way atomic swap, row-level locking, idempotency, concurrency tests with many threads.
3. Week 3: multi-party swaps via cycle detection, atomic execution or full rollback.
4. Week 4: Locust load tests with recorded numbers, README with architecture diagram, optional notifications.

## Status

* Repo created and `schema.sql` committed and pushed.
* &#x20;PostgreSQL 17 installed locally; `schema.sql` loaded into the `seatswap` database, and all five tables exist.
* &#x20;Next: Python environment setup and the first FastAPI endpoints.Working with the author
* The author is a beginner with Git, the terminal, and backend development. Give exact commands for Windows PowerShell,
one small step at a time, and explain why each step matters.
* For the core logic (swap execution, locking, cycle detection), prefer guiding and reviewing over handing over finished
code, so the author can explain every decision in interviews. Confirm this preference with the author.
* Point out mistakes and weak design honestly, and keep scope from growing.
* SyncMesh (an offline sync library) is a separate, later project. Do not mix it into this repo.

