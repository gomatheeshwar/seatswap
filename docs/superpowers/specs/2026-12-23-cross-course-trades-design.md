# Cross-course trades, with theory and lab moving together

Status: approved by the author on 2026-12-23. Builds on `2026-12-21-project-direction-design.md`.
Items marked *(Claude's call)* were filled in by Claude and approved with the design.

## Intent and the why

Students trade seats by both dropping and both re-registering, and others snipe the freed seats. SeatSwap already
swaps faculties of one course with no seat ever free. This piece extends that to all four trade kinds (other faculty,
other slot, other subject, other subject and slot), in circles of up to 5 students that may mix kinds.

## Goals

- "I hold X, I want Y" works for X and Y in any course, all at once or not at all.
- Theory and lab of a course move together, and seat counts match the real classes.
- No seat is ever free during a trade, no student ends up with a clash, and no matching pair of requests is missed.
- Every existing guarantee still holds: idempotent retries, cancel, drop, expiry, rollback.

## Non-goals

- Checking whether a student really has a backlog, prerequisites or credit limits.
- Trading only the theory or only the lab when a student holds both (except changing lab group, below).
- Finding the best set of circles. We take the shortest circle for each new request, as today.

## Anti-goals

- Two requests that complete each other both staying `pending`, with no error to show it.
- A student left with half a course.

## Theory and lab

What the author described from VTOP: a fresh student picks a theory faculty and slot, and then the labs tied to that
theory class appear and one must be chosen. Theory alone isn't allowed, and a lab can't come first. A student who
passed one part and failed the other registers for only the failed part.

Theory and lab stay separate offerings, each with its own seats:

```
BCSE303L  Dr. P   B1+TB1     70 seats
BCSE303P  Dr. P   L39+L40    35 seats   tied to Dr. P's theory class
BCSE303P  Dr. S   L39+L40    35 seats   tied to Dr. P's theory class (split lab group)
```

A **unit** is what a student holds, gives up or gains as one thing: `(theory, lab)`, or a single offering for a
one-part course (such as BENG102P) or a repeater.

- A lab course names its theory course, and each lab offering names its theory class. The course link is what makes a
  lab compulsory, so a theory class whose labs aren't entered yet can't be taken alone. *(Claude's call)*
- The database refuses a lab tied to a class of the wrong course. A lab that overlaps its own theory class is refused
  when it is created (400), because nobody could register for the pair. *(Claude's call)*

## Behaviour

### Register

`POST /registrations` takes `offering_id`, optional `lab_offering_id`, and `repeating` (default false).
*(Claude's call: one request instead of VTOP's two steps, so a lab filling up in between can't leave half a course.)*

| Request | Result |
|---|---|
| Theory + a lab tied to it | Both seats, or neither (409 if either is full or clashes) |
| One-part course | As today |
| Theory of a course with a lab, no lab given | 400: a lab must be chosen |
| Lab not tied to that theory class | 400 |
| Lab as `offering_id`, not repeating | 400: choose the theory class first |
| `repeating: true`, one part | That part only |
| `repeating: true` with a `lab_offering_id` | 400 |
| Student already holds either part of the course | 409 |

A student who failed both parts registers like a fresh student, for theory and lab together. Repeaters use the class's
normal seats (confirmed by the author).

SeatSwap trusts `repeating`: the college's system has the results, SeatSwap doesn't. In VIT a failed course has an N
grade: N1 (failed one or more components), N2 (debarred for low attendance), N3 (absent for the final test) or N4
(debarred for malpractice). SeatSwap doesn't store or check grades; the system calling it turns them into `repeating`.

### Drop

Dropping either registration of a `(theory, lab)` unit drops both and gives both seats back. Pending requests giving
up that unit are cancelled in the same transaction, as today. (Confirmed by the author.)

### Trade request

`POST /swap-requests` gains an optional `to_lab_offering_id`. `from_offering_id` is the theory class when the student
holds both parts; SeatSwap looks up which lab they hold and stores it with the request.

- What they want must be a complete unit: theory with one of its labs, or a one-part course.
- **Changing lab group** is a normal trade: from `(Dr. P theory, Dr. P lab)` to `(Dr. P theory, Dr. S lab)`.
- **A repeater trades only for the same part of the same course** (Dr. P's BCSE303L for Dr. Q's). Anything else is
  refused (400), because it could never complete: only another repeater of that part can take their seat, since a
  full student taking it would leave a lab seat free. (Confirmed by the author.)
- Wanting a course the student already holds (other than the one they give up) is refused (409).
- Every class time gained is checked against everything the student keeps (409 on a clash).

### Matching

- A circle is made of units: each student's wanted unit is exactly the unit the next one gives up. So every single
  offering, theory and lab, loses as many students as it gains.
- A student appears **at most once** in a circle. Two pending trades can still both happen, in separate circles.
- The search must return the shortest valid circle of at most 5 if one exists, older requests first. Skipping a repeated
  student must not hide another valid circle.
- Before searching, pending requests that can't run are expired: the student no longer holds exactly that unit, the
  wanted unit now clashes, or they now hold the wanted course.
- If something changes between the search and the moves (a clash, or the student just registered for the wanted
  course), nobody moves and the new request stays `pending`.

### Registration ids

A trade within the same course keeps the registration's id, as today. A trade into another course makes a new
registration with a new id. So if a student's drop arrives just after a trade moved them from BCSE303 to BENG102, they
get a 404 instead of silently losing BENG102. *(Claude's call)*

## Locking

**One trade lock for the whole system.** Everyone takes locks in the same order, so nobody can wait in a circle:

> trade lock → offerings (lowest id first) → students (lowest id first) → registrations

| Action | Trade lock | Offerings | Students |
|---|---|---|---|
| Register | none | the 1 or 2 it takes seats in | the student |
| Drop | shared | the 1 or 2 it gives back | none |
| Create a trade request | exclusive | none | everyone in the circle |
| Cancel a trade request | exclusive | none | none |

- **Exclusive** means one at a time, so two requests that complete each other can't miss each other. **Shared** means
  drops run side by side, but never during a trade, so a trade can't move a registration that is being dropped.
- A trade needs no offering locks: it never changes `seats_taken`, so a register at the same moment sees a full
  class stay full.
- The database rules (seat limit, one registration per course, no overlapping times) remain the final guarantee.
- It is a PostgreSQL advisory lock held until the transaction ends. *(Claude's call)*

## Approaches

**Theory and lab**
- *Combined offering, plus separate repeater offerings.* Least work, but one class must be split into fixed seat pools,
  so repeater seats can sit empty while the class is full.
- *Separate offerings that move together.* **Chosen by the author.** Real seat counts, and split labs fit.

**Locking**
- *One trade lock.* **Chosen by the author.** Simple to prove and explain. Trades run one at a time, so there is a
  limit on trades per second, which Week 4 measures and the README reports.
- *Lock only the courses in the circle.* More trades at once, but two requests can miss each other while searching.
- *Background matcher.* Fast responses, but no immediate answer, and a second program to run and recover.

## How we will know it works

Tests are written first and existing tests are not weakened. Tests that compare whole responses gain the new fields;
forced-timing tests may need to hold a different lock to create the same race. One test must change its meaning:
`test_to_offering_in_other_course_is_rejected` checks the same-course rule that this design removes, so it becomes a
test that such a request is accepted.

- All four trade kinds, a circle mixing them, and a lab-group change.
- One failed part (lab full, lab clash) gives the other seat back; a failure mid-trade moves nobody.
- Each refusal in the tables and lists above.
- A student with two pending trades: never twice in one circle, and another valid circle is still found.
- Concurrency:
  - many opposite cross-course requests at once all execute;
  - outsiders registering during a cross-course trade never get a seat, in theory or lab;
  - a drop racing a trade that moves the same student, with forced timing;
  - registers, drops and trades mixed on the same students: no 500s, and at the end no clashes, correct seat counts
    and nobody with half a course.
- The missed-match test must fail when the trade lock is removed on purpose.

## Constraints

- Done by Dec 27. No new dependencies. The ledger stays the only code that writes registrations or seats, and knows
  units only as groups of offerings; the theory/lab rules live outside it.
- The schema changes, so the dev database must be reloaded at the end (ask the author first).

## Left to the builder

- Column and function names, exact error wording, and how the database enforces the two links.
- The search algorithm, as long as it meets the rules above and stays bounded.
- Whether a register response shows the lab as a nested object or extra fields.
- Loading every pending request for each search is fine for now. Optimise only if the Week 4 numbers show a need.
