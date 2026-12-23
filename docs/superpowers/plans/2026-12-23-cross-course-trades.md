# Cross-course Trades Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Trade any offering for any other, across courses, in circles of up to 5, with theory and lab moving together.

**Architecture:** A *unit* is a tuple of offering ids, `(theory, lab)` or `(offering,)`. The ledger places, removes and
rotates units without knowing what theory and lab are; those rules live in a new `units.py`. One trade lock (a
PostgreSQL advisory lock) replaces the per-course locks, and the circle search runs on units.

**Tech Stack:** Python 3.13, FastAPI, psycopg 3 (raw SQL), PostgreSQL 17, pytest.

**Spec:** `docs/superpowers/specs/2026-12-23-cross-course-trades-design.md`

## Global Constraints

- No new dependencies. Never read or print `.env`. Never weaken, skip or delete a test.
- `ledger.py` is the only code that writes `registrations`, `registration_meetings` or `seats_taken`.
- Lock order everywhere: trade lock, then offerings (lowest id first), then students (lowest id first), then registrations.
- A circle has at most 5 students (`MAX_CYCLE_LENGTH = 5`) and a student at most once.
- Error statuses: 400 bad reference or rule, 404 unknown id, 409 conflict with current state, 422 malformed body.
- Existing error messages stay word for word. No attribution lines in commit messages.
- **Full suite** means both of these at the same time (they use different schemas), expecting no failures:
  `.venv/Scripts/python.exe -m pytest -q tests/test_concurrency.py` and
  `.venv/Scripts/python.exe -m pytest -q --ignore=tests/test_concurrency.py`.
  Never run two copies of `test_concurrency.py` at once: they share a schema.

## Review Focus

1. A student has two pending trades that want the same course: after one runs, the other becomes `expired`, never a 500 (Task 5).
2. Two drops at once, one naming the theory registration and one the lab: one 204, one 404, each seat back once (Task 6).
3. "Repeat theory" and "repeat lab" of one course sent at once by one student: only one succeeds (Task 6).
4. A retry with the same key after the student has moved to another course returns the stored `executed` request (Task 5).
5. A lab-group change, where the theory class is both given up and gained: it works even when everything is full (Tasks 3, 5).

## Files

| File | Change |
|---|---|
| `schema.sql` | Links from lab to theory (courses and offerings); lab columns on `swap_requests` |
| `units.py` (new) | Theory/lab rules: which units are allowed, which unit a student holds |
| `ledger.py` | `lock_trades`; `place`, `remove`, `rotate` work on units; `lock_course` goes |
| `cycles.py` | Edges carry units and a student; no student twice |
| `main.py` | New request fields; trades across courses |
| `tests/test_units.py` (new) | Links, and register and drop of units through the API |
| Other tests | Mechanical call changes, plus the new tests below |

---

### Task 1: Labs know their theory class

**Files:** Modify `schema.sql`, `main.py` (`CourseCreate`, `create_course`, `OfferingCreate`, `create_offering`),
`tests/test_courses.py`, `tests/test_offerings.py`. Create `tests/test_units.py`.

**Interfaces produced:** columns `courses.theory_course_id`, `offerings.theory_course_id`, `offerings.theory_offering_id`
(all nullable, set only on labs); the same-named optional fields `theory_course_id` on `POST /courses` and
`theory_offering_id` on `POST /offerings`, echoed in responses.

- [ ] **Step 1: Write the failing tests** in `tests/test_units.py`. Helper fixture `bcse303(client)` creates BCSE303L, then
  BCSE303P with `theory_course_id`, Dr. P's theory `B1+TB1`, and labs for Dr. P and Dr. S, both `L39+L40`, tied to it.
  It returns `SimpleNamespace(theory_course, lab_course, theory, lab_p, lab_s)`, all ids. Capacities default to 2.

| Test | Request | Expect |
|---|---|---|
| `test_lab_course_and_lab_name_their_theory` | the fixture | 201s, links echoed in the responses |
| `test_unknown_theory_course` | course with `theory_course_id: 999` | 400 `Theory course does not exist` |
| `test_lab_course_cannot_have_its_own_lab` | course whose theory is BCSE303P | 400 `A lab course can't have a lab of its own` |
| `test_theory_course_has_one_lab_course` | second lab course for BCSE303L | 409 `That course already has a lab course` |
| `test_lab_must_name_its_theory_class` | BCSE303P offering without the link | 400 `A lab must name its theory class` |
| `test_only_a_lab_names_a_theory_class` | BCSE303L offering with the link | 400 `Only a lab can have a theory class` |
| `test_theory_class_of_another_course` | lab tied to another course's offering | 400 `Theory class is not in this lab's theory course` |
| `test_lab_overlapping_its_theory` | theory `B1`, lab `L7+L8` (both Tue 08:00) | 400 `Lab overlaps its theory class` |
| `test_database_refuses_a_lab_tied_to_the_wrong_course` | raw SQL insert | `ForeignKeyViolation` |

- [ ] **Step 2:** Run `pytest -q tests/test_units.py`. Expected: all fail (422 for the unknown fields).
- [ ] **Step 3: Schema.** On `courses`: `theory_course_id BIGINT UNIQUE REFERENCES courses(id)`,
  `CHECK (theory_course_id <> id)`, `UNIQUE (id, theory_course_id)`. On `offerings`: `theory_course_id`,
  `theory_offering_id`, `CHECK ((theory_course_id IS NULL) = (theory_offering_id IS NULL))`, and
  `FOREIGN KEY (course_id, theory_course_id) REFERENCES courses (id, theory_course_id)`,
  `FOREIGN KEY (theory_offering_id, theory_course_id) REFERENCES offerings (id, course_id)`.
- [ ] **Step 4: Endpoints.** Implement the table. The server looks up `offerings.theory_course_id`; clients never send it.
- [ ] **Step 5:** In `test_courses.py` and `test_offerings.py`, add the new null field to the whole-response comparisons only.
- [ ] **Step 6:** Full suite passes. Commit: `Link labs to their theory class`.

### Task 2: The circle search works on units and students

**Files:** Modify `cycles.py`, `tests/test_cycles.py`, `main.py` (`execute_cycle`).

**Interfaces produced:** `Unit = tuple[int, ...]`;
`SwapEdge(request_id: int, student_id: int, from_unit: Unit, to_unit: Unit)`;
`find_cycle(new, pending, max_length=5) -> list[SwapEdge] | None` (same contract, plus: no student twice).

- [ ] **Step 1:** Change the test helper to `edge(request_id, a, b, student=None)`, with `student` defaulting to
  `request_id` and the units as `(a,)`, `(b,)`. Add the failing tests:

```python
def test_a_student_is_never_in_a_circle_twice():
    pending = [edge(1, Y, Z, student=7), edge(2, Z, X, student=7)]
    assert find_cycle(NEW, pending) is None

def test_the_new_requests_student_is_not_used_again():
    assert find_cycle(edge(100, X, Y, student=7), [edge(1, Y, X, student=7)]) is None

def test_a_repeated_student_does_not_hide_a_longer_circle():
    # Y->Z->X needs student 7 twice; Y->W->V->X is longer but valid.
    pending = [edge(1, Y, Z, student=7), edge(2, Z, X, student=7), edge(3, Y, W), edge(4, W, V), edge(5, V, X)]
    assert ids(find_cycle(NEW, pending)) == [100, 3, 4, 5]

def test_a_younger_parallel_request_is_used_if_the_oldest_repeats_a_student():
    pending = [edge(1, Y, Z, student=7), edge(2, Y, Z), edge(3, Z, X, student=7)]
    assert ids(find_cycle(NEW, pending)) == [100, 2, 3]

def test_theory_with_another_lab_is_another_unit():
    new = SwapEdge(100, 100, (1, 2), (5,))
    assert find_cycle(new, [SwapEdge(1, 1, (5,), (1, 3))]) is None

def test_many_parallel_requests_stay_fast():
    """Student 7 is needed for both the first and the last step, so all 200 x 200 paths between are dead ends."""
    pending = [edge(1, Y, Z, student=7), edge(2, V, X, student=7)]
    pending += [edge(1000 + n, Z, W) for n in range(200)] + [edge(2000 + n, W, V) for n in range(200)]
    started = time.perf_counter()
    assert find_cycle(NEW, pending) is None
    assert time.perf_counter() - started < 1
```

- [ ] **Step 2:** Run `pytest -q tests/test_cycles.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** The tests don't determine the algorithm, so use this one:
  1. Drop every edge of `new.student_id`. Of the edges with the same `(from_unit, to_unit)`, keep the oldest
     `max_length`. (That is always enough: the rest of a circle uses at most `max_length - 1` other students.)
  2. Search backwards from `new.from_unit` for each unit's distance to it, ignoring students.
  3. For each length from the start's distance up to `max_length - 1`, search depth-first from `new.to_unit`, oldest edge
     first. Skip students already in the path and units too far away for the steps left. The first path found wins.
- [ ] **Step 4:** In `execute_cycle`, build edges with one-offering units, and drop `student_of`.
- [ ] **Step 5:** Full suite passes. Commit: `Search for trade circles by unit, each student at most once`.

### Task 3: The ledger moves units, under one trade lock

**Files:** Modify `ledger.py`, `tests/test_ledger.py`, `main.py` (call sites only), `GLOSSARY.md` (unit, trade lock).

**Interfaces produced:**
- `Placement(registration_id, course_id, offering_id)` and `Removal(student_id, offering_id)`
- `lock_trades(conn, *, shared: bool = False) -> None`
- `place(conn, student_id: int, unit: Unit) -> list[Placement]`, in the order of `unit`
- `remove(conn, registration_ids: list[int]) -> list[Removal]`: all of them, or `RegistrationNotFound`
- `rotate(conn, moves: list[tuple[int, Unit, Unit]]) -> None`
- `_move(conn, student_id, from_unit, to_unit)` keeps its name and argument order (a test patches it)

- [ ] **Step 1:** Update existing calls: `place(db, s, x)` becomes `place(db, s, (x,))`, `remove(db, r)` becomes
  `remove(db, [r])`, and rotate moves use `(x,)`. Results are now lists. Add the failing tests:

| Test | Asserts |
|---|---|
| `test_place_unit_takes_both_seats` | 2 registrations, both seat counts 1, meetings of both saved |
| `test_place_unit_with_full_lab_takes_nothing` | `OfferingFull` matching `f"Offering {lab} is full"`; theory seats 0 |
| `test_place_unit_with_clashing_lab_takes_nothing` | `Clash`; both seat counts 0 |
| `test_remove_unit_gives_both_seats_back` | two `Removal`s, both seat counts 0 |
| `test_remove_with_one_unknown_id_removes_nothing` | `RegistrationNotFound`; the known one is still held |
| `test_rotate_across_courses` | full `(t1, l1)` ↔ full `(b,)`: students exchanged, meetings replaced, seats unchanged |
| `test_rotate_lab_group_only` | `(t, l1)` ↔ `(t, l2)`, all full: labs exchanged, theory registrations keep their ids |
| `test_rotate_refuses_units_that_leave_a_lab_seat` | `(t1, l1)` ↔ `(t2,)`: `ValueError` "unbalanced" |
| `test_rotate_into_a_course_already_held_moves_nobody` | `AlreadyInCourse`; nobody moved |
| `test_same_course_move_keeps_the_registration_id` | id unchanged |
| `test_other_course_move_makes_a_new_registration` | old id gone, new id present |

- [ ] **Step 2:** Run `pytest -q tests/test_ledger.py`. Expected: the new tests fail.
- [ ] **Step 3: `lock_trades`.** `SELECT pg_advisory_xact_lock('registrations'::regclass::oid::bigint)`, or
  `pg_advisory_xact_lock_shared` when shared. Keyed on the table so each schema (each test run) has its own lock.
- [ ] **Step 4: `place`.** Take the seats lowest offering id first, then lock the student, then insert. For a one-offering
  unit the message stays `Offering is full`.
- [ ] **Step 5: `remove`.** `lock_trades(shared=True)`, lock the offerings lowest id first with `FOR NO KEY UPDATE`, delete,
  give the seats back. Raise if fewer rows were deleted than asked for.
- [ ] **Step 6: `rotate` and `_move`.** `rotate` takes `lock_trades()`, then the students; no offering locks. Balance is
  counted per single offering over all units. In `_move`, a gained offering whose course matches a given-up registration
  updates that row; other given-up rows are deleted before new ones are inserted. Old meetings go before new ones arrive.
  A wrong holder still raises `RuntimeError`.
- [ ] **Step 7:** Delete `lock_course`. In `main.py`, requests and cancels call `lock_trades()`. The drop route calls
  `lock_trades(shared=True)` first, so its look-up can't go stale.
- [ ] **Step 8:** Full suite passes. If a forced-timing test no longer lines up, change only which lock its blocker holds.
  Commit: `Move whole units in the ledger under one trade lock`.

### Task 4: Register and drop theory with lab

**Files:** Create `units.py`. Modify `main.py`, `tests/test_units.py`, `tests/test_registrations.py`.

**Interfaces produced (`units.py`):**
- `class UnitError(Exception)`: message safe to show; `main.py` maps it to 400
- `chosen_unit(conn, offering_id: int, lab_offering_id: int | None, *, repeating: bool) -> Unit`: raises `UnitError`, or
  `ledger.UnknownOffering` when `offering_id` doesn't exist
- `held_unit(conn, student_id: int, offering_id: int) -> Unit | None`: the whole unit, theory first, that contains the
  offering; `None` if the student doesn't hold it
- `is_repeater_unit(conn, unit: Unit) -> bool`: one part of a course that has two

**API:** `POST /registrations` accepts `lab_offering_id: int | None = None` and `repeating: bool = False`. The response is
`{id, student_id, offering_id, course_id, lab}`, where `lab` is `null` or `{id, offering_id, course_id}`.

- [ ] **Step 1: Failing tests** in `tests/test_units.py`:

| Test | Expect |
|---|---|
| `test_register_theory_with_lab` | 201, `lab` filled in, both seat counts 1 |
| `test_theory_without_lab` | 400 `Choose a lab for this theory class` |
| `test_lab_without_theory` | 400 `Choose the theory class first` |
| `test_lab_of_another_class` | 400 `Lab does not belong to this theory class` |
| `test_full_lab_leaves_theory_seat_free` | 409, both seat counts unchanged |
| `test_repeater_takes_one_part` (theory, lab) | 201, `lab` null, only that seat taken |
| `test_repeater_with_a_lab_too` | 400 `A repeating student registers for one part only` |
| `test_repeater_cannot_add_the_other_part` | 409 `Student already holds the other part of this course` |
| `test_dropping_either_part_drops_both` (theory id, lab id) | 204, no registrations, both seat counts 0 |
| `test_repeater_drop` | 204, one seat back |

- [ ] **Step 2:** Run them. Expected: fail with 422 for the unknown fields.
- [ ] **Step 3:** Implement `units.py`, then the routes. The "other part" check runs **after** `ledger.place`, while the
  student is locked, inside a savepoint around both, so two simultaneous requests can't both pass it.
- [ ] **Step 4:** The drop route finds the unit through `held_unit` and passes all its registration ids to `ledger.remove`.
- [ ] **Step 5:** Add `"lab": None` to the whole-response comparison in `test_registrations.py`. Full suite passes. Commit:
  `Register and drop theory and lab together`.

### Task 5: Trades across courses

**Files:** Modify `schema.sql` (`swap_requests`), `main.py`, `tests/test_swap_requests.py`.

**Interfaces consumed:** everything from Tasks 2 to 4.

**API:** `POST /swap-requests` accepts `to_lab_offering_id: int | None = None`. Responses add `from_lab_offering_id` and
`to_lab_offering_id`.

- [ ] **Step 1: Failing tests** in `tests/test_swap_requests.py`. Rename `test_to_offering_in_other_course_is_rejected` to
  `test_to_offering_in_other_course_is_accepted`, expecting 201 (the spec removes the old rule).

| Test | Expect |
|---|---|
| `test_same_slot_other_subject` and `test_other_subject_and_slot` | second request `executed`, students exchanged |
| `test_circle_mixing_trade_kinds` | 3 students: faculty swap, subject trade, subject and slot trade; all `executed` |
| `test_theory_and_lab_move_together` | `(t1, l1)` ↔ a one-part course, all full; seat counts unchanged |
| `test_lab_group_change` | `(t, lab_p)` ↔ `(t, lab_s)`, all full; `executed` |
| `test_wanted_theory_needs_a_lab` | 400 `Choose a lab for this theory class` |
| `test_from_offering_is_the_lab` | 400 `Use the theory class as from_offering` |
| `test_wanting_the_unit_already_held` | 400 `Student already holds what they want` |
| `test_wanting_a_course_already_held` | 409 `Student already holds the wanted course` |
| `test_gained_lab_clashes` | 409, existing clash message |
| `test_repeaters_trade_the_same_part` | Dr. P's theory ↔ Dr. Q's theory, both repeating; `executed` |
| `test_repeater_wants_anything_else` (other course, lab) | 400 `A repeating student can only trade for the same part of the same course` |
| `test_registering_the_wanted_course_expires_the_request` | `expired`, and a younger request is used instead |
| `test_two_pending_trades_for_the_same_course` | one `executed`, the other `expired` after the next search |
| `test_two_pending_trades_never_in_one_circle` | the only circle uses one student twice: all stay `pending` |
| `test_retry_after_moving_to_another_course` | 200, `executed` |
| `test_drop_of_either_part_cancels_the_trade` | `cancelled` |

- [ ] **Step 2:** Run them. Expected: fail.
- [ ] **Step 3: Schema.** Add nullable `from_lab_offering_id` and `to_lab_offering_id` (foreign keys to `offerings`). Replace
  the check with `(from_offering_id, from_lab_offering_id) IS DISTINCT FROM (to_offering_id, to_lab_offering_id)`.
- [ ] **Step 4: Creating a request.** Order: trade lock, idempotency key, held unit, wanted unit (`chosen_unit`), repeater
  rule, course already held, clash, insert, search. The body stays a 422 when `to_offering_id == from_offering_id` with
  no `to_lab_offering_id`.
- [ ] **Step 5: `usable_requests(conn) -> list[SwapEdge]`**, for the whole system. Write the "clashes" and "already holds the
  wanted course" conditions once, as SQL constants over an alias `s` with the request's columns. Use them both for
  expiry and, with `s` as a one-row `VALUES`, for the 409s. The unit being given up never counts.
- [ ] **Step 6:** `execute_cycle` catches `AlreadyInCourse` as well as `Clash`: nobody moves, the request stays `pending`.
- [ ] **Step 7:** Full suite passes. Commit: `Trade across courses, with theory and lab together`.

### Task 6: Prove it under concurrency

**Files:** Modify `tests/test_concurrency.py`; fix whatever the tests find.

- [ ] **Step 1:** Add `whole_units(db)`: true if every student holding one part of a two-part course registered for it as a
  repeater (the tests pass the set of repeater ids). Assert `counts_match` in the `committed_db` teardown next to
  `no_clashes`.
- [ ] **Step 2:** Write the tests:

| Test | Asserts |
|---|---|
| `test_opposite_cross_course_requests_never_miss_each_other` | 10 want `(t, l)`→`(b,)`, 10 the reverse, all at once: all 20 `executed` |
| `test_outsiders_cannot_take_a_seat_during_a_cross_course_trade` | full classes; outsiders try both courses: all 409 |
| `test_drop_waiting_while_a_trade_moves_the_student_to_another_course` | forced timing: drop gets 404, the traded seat is kept |
| `test_dropping_theory_and_lab_at_once` | one 204, one 404; each seat back once |
| `test_repeating_both_parts_at_once` | one 201, one 409 |
| `test_registers_drops_and_trades_mixed` | 40 mixed requests on 10 students: no 500s; `counts_match`, `no_clashes`, `whole_units` |

- [ ] **Step 3:** Run the file 3 times in a row. Expected: passes every time.
- [ ] **Step 4: Break it on purpose.** Without editing the repo, run
  `test_opposite_cross_course_requests_never_miss_each_other` with `ledger.lock_trades` patched to do nothing. Expected:
  it fails. Record what happened for the docs. Commit: `Test cross-course trades under concurrency`.

### Task 7: Docs, real server and dev database

**Files:** Modify `docs/HOW_IT_WORKS.md`, `AGENTS.md`, `GLOSSARY.md`, and in `.claude/skills/verify-seatswap/`: `verify.py`
(add `units.py` to `CODE_FILES`), `SKILL.md`, `features/`.

- [ ] **Step 1:** Rewrite section 7 of `HOW_IT_WORKS.md` for units, circles and the trade lock (this also closes the known
  docs gap), and correct every `lock_course` mention there and in `AGENTS.md`. Keep beginner language.
- [ ] **Step 2:** With the `verify-seatswap` skill, run a theory+lab for one-part course trade on a real server. Expected:
  both requests `executed`, seat counts unchanged.
- [ ] **Step 3:** Update the `AGENTS.md` Status, including the final test count. Full suite passes. Commit:
  `Document cross-course trades`.
- [ ] **Step 4:** Ask the author before reloading the dev database, showing what it holds at that moment.
