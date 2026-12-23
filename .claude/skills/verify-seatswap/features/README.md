# SeatSwap verification map

This folder is the maintained source for verifying SeatSwap's user-facing behaviour: its HTTP routes. Read this index
before driving the server, then use the matching feature file as the recipe.

## Baseline preconditions

- A run started with `verify.py launch --run-id <id>` as a background task (see `../SKILL.md`), and
  `verify.py wait --run <id>` printed `READY`.
- `verify.py doctor` passes for that run.
- The run's schema holds only the sentinel rows (reg_no, course code and slot code `__VERIFY__`). Launch a fresh run
  rather than reusing one another recipe has already changed, unless a recipe says it continues from another.
- Never drive a run you did not launch. If several exist, pass `--run <id>` to every command.

## Driving conventions

- Commands are written as `verify.py <args>`. Run each one from the repo root as
  `.venv\Scripts\python.exe .claude\skills\verify-seatswap\verify.py <args>` (PowerShell) or
  `MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-seatswap/verify.py <args>` (Git Bash; without the
  prefix Git Bash rewrites `/students` into a Windows path). Keep names, keys and quoting literal.
- `<name>` in a command is an id read from an earlier response in the same recipe, for example `<asha>` is the `id`
  that `POST /students` returned for Asha. Never assume an id's value: the sentinel takes the first ids.
- `key=value` sends a string and `key:=value` sends JSON. Ids and capacities always use `:=`.
- Change data only through `verify.py call`. Use `verify.py db` (read-only) for the second view of what changed.
- Give every evidence step a `--label` that starts with the sub-feature id, for example
  `--label swap-two-way-ravi-closes`.

## Proof and skip reporting

- Every mutation's proof is its response (status and body) **and** a second, read-only view: a `verify.py db` query or a
  `GET /swap-requests/{id}`.
- Refusals are proved by status, the exact `detail`, and a `db` query showing that nothing changed.
- Swap outcomes are proved by the final `GET` status and the `registrations` rows, not by the creating response alone.
- Record the feature file and sub-feature ids with the list of evidence files.
- Report a step that could not run with the command tried and the unmet precondition. Do not report a sub-feature as
  verified through a different one.
- Concurrency guarantees cannot be shown by driving one request at a time. Say so and point to
  `tests/test_concurrency.py` rather than claiming them.

## Feature entry contract

Each feature file starts with an H1 title and one paragraph describing the user-visible behaviour, then exactly four H2
sections in this order:

1. `Sub-features`: short ids, one line each.
2. `How to get to it (user POV)`: every route a client uses.
3. `Driving it with verify.py`: starts with `Preconditions:`, then labelled bullets pairing each action with an exact
   command and its observable result.
4. `Gotchas`: traps that waste or invalidate a run.

Keep implementation details out. Name only routes, request fields, required state, commands and observable proof.

## Features

- [Catalogue setup](./catalog.md): create students, courses and offerings, with duplicate and validation refusals.
- [Register and drop](./register-and-drop.md): take a seat, refusals when full or already in the course, drop gives the
  seat back.
- [Swap requests](./swaps.md): pending requests, two-way and three-way swaps between full offerings, idempotent retries,
  validation.
- [Theory and lab, and trades across courses](./units-and-trades.md): register and drop theory with its lab, repeaters, and
  trade both parts for another course.
- [Cancel a swap request](./cancel.md): cancel, repeat cancel, can't cancel an executed request, drop cancels pending
  requests.
