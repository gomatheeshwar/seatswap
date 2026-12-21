# SeatSwap project direction, Dec 21 to Jan 3

## Intent and the why

In VIT's FFCS, registration is first come, first served inside timed windows ordered by CGPA and attendance,
plus an open session (about 8:00 to 11:30 PM). Students in late windows often miss the faculty, slot or
subject they want, so they trade: they post "have X, want Y" in branch WhatsApp groups, agree on a time, both
drop, and each grabs the other's seat. VTOP's Modify only moves you into an offering with free seats, so two
full offerings can't be swapped directly. In the seconds between drop and grab, students who keep refreshing
popular faculties take the freed seat. The author has seen this go wrong for many people, more than once.

SeatSwap shows that a registration system can make these trades atomic, so no seat is ever free to snipe.
It also finds trades WhatsApp can't: three-way and longer cycles, across groups.

## Goals

By January 3, 2027, SeatSwap is:

1. **Resume-ready**: a working, tested engine with measured load-test numbers and a README that tells the
   real story above.
2. **Pitchable to VIT** (Software Development Cell): the evidence that their system could stop seat sniping
   during trades.

Success means:
- All four trade kinds work, atomically, in cycles of up to 5 students, with theory and lab moving together.
- No student ever holds clashing classes.
- A load test with simulated snipers records that no sniper ever gets a seat freed by a trade.
- The author can explain and defend every design decision.

## The four trade kinds (the author's requirement)

1. Same subject, different faculty.
2. Same subject, different slot.
3. Same slot, different subject.
4. Different subject and different slot, as long as each student's timetable has the new times free.

All four are one model: a request is "I hold offering X, I want offering Y", with X and Y in any course.
Kinds 1 and 2 work today, because the course is the same. Kinds 3 and 4 remove the same-course rule. A
student names the exact offering they want.

**Theory and lab move as one unit (the author, from real FFCS).** When a course has a theory part and a lab
part with the same faculty (such as BCSE303L and BCSE303P), changing the theory faculty changes the lab
faculty too. So a trade moves both registrations or neither, and every trade kind (faculty, slot or subject)
gives up and gains whole units. A course that is theory only or lab only (such as BENG102P) trades alone. How
a unit is modelled (one combined offering, or linked offerings that move together), and how split lab groups
under one theory class fit in, is decided in the trades design session. Clash checking is per registration
and doesn't depend on this.

**A trade is refused if any part of the unit clashes (the author).** Different faculties of the same course
usually share theory slots but almost never share lab slots, because there is usually only one lab room. For
example, VLSI with faculty P is B1+TB1 plus lab L39+L40, and faculty Q is B1+TB1 plus lab L37+L38. The theory
times match, but Q's lab may clash with something the student already holds. So, for every student in a
cycle, all the class times of the unit they gain (theory and lab) are checked against everything they will
still hold. The unit they give up doesn't count, because they leave it. The check happens at three points:
- when the request is created (409 for the requester);
- when the cycle is built (usable requests only, so a clashing move never enters a cycle);
- in the database's exclusion constraint, which is the final guarantee and turns a race into a refused trade
  instead of a clash.

## Non-goals

- Connecting to VTOP in any way. Atomicity needs control of the database, which only VIT has.
- Course categories, compulsory-course ordering, invoices and venues.
- Credit limits (min 16, max 30) and eligibility to take a course (prerequisites, curriculum). *Claude's
  call; the author did not object.*
- A frontend. FastAPI's `/docs` page is the demo UI. *Claude's call.*
- The matching app that replaces WhatsApp (route A): a later, separate phase on the same engine.

## Anti-goals

- Anything that asks for, stores or uses a student's VTOP password.
- A "sniper-proof" claim that only holds in single-request tests and fails under concurrency.

## Constraints

- 11 days, holidays included. Backend only, using the existing stack (FastAPI, PostgreSQL 17, psycopg, pytest,
  Locust). No new dependencies without asking (`btree_gist` is already approved).
- Existing rules: the ledger is the only code that writes registrations or seat counts; the database enforces
  invariants; never weaken a test.

## Approaches

Direction:
- A. A real matching app driving VTOP: rejected. It can't be atomic, and it would need students' passwords.
- B. The engine as proof, pitched to VIT.
- C. B now, A later. **Chosen by the author.**

Order of work:
- 1. Finish the project first, then add trades and redo the numbers.
- 2. Feature order with a buffer. **Chosen by the author**: each piece is built once, and the load test
  measures the final locking design.

## Schedule (chosen by the author)

| Dates | Work |
|---|---|
| Dec 21-22 | Timetable clash checking: the approved plan, revision of Dec 21 |
| Dec 23-27 | Cross-course trades: short design session first, then the new locking, concurrency tests and a forced-timing drop-vs-trade test |
| Dec 28-30 | Week 4: Locust load tests including the sniper scenario, README with diagram, `HOW_IT_WORKS.md` brought up to date |
| Dec 31-Jan 3 | Buffer: fixes, final review, the author walks through every decision |

## Decided

- Clash checking comes first: trade kind 4 depends on it.
- Cycles may mix trade kinds (a faculty swap and a subject trade in one cycle). This replaces the earlier
  "exact same slot_code, never mixed with faculty swaps" agreement for piece 2. *Claude's call, following
  from the author's four kinds.*
- `UNIQUE (student_id, course_id)` stays, so a trade into a course the student already holds is refused.
- AGENTS.md is updated with this direction and the reasons for never touching VTOP. *Claude's call.*
- The VIT timetable goes in its own seed file, not `schema.sql`, so the engine stays reusable. The tests load
  both. *Claude's call; this changes the clash plan's step 1.*

## Left to the builder (and to the trades design session)

- The locking design for cross-course trades. Today's `lock_course`, and `ledger.remove`'s reasoning that "a
  swap never leaves the course", no longer hold. Options run from one system-wide swap lock to finer-grained
  locks, and are decided in the trades design session.
- How a trade changes a registration's `course_id` (with the FK on `(offering_id, course_id)`), and how
  `swap_requests` validation changes.
- How a theory+lab unit is modelled, and how seat counts and `rotate`'s balance rule apply to units.
- The exact sniper scenario and load profile in Locust.
