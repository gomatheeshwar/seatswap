---
name: verify-seatswap
description: Launch a disposable SeatSwap HTTP server (FastAPI + PostgreSQL) on its own port and schema, drive its endpoints the way a client would (students, courses, offerings, register/drop, swap requests, cancel), and capture response and database evidence. Use to prove a SeatSwap feature or fix works in the running app, beyond pytest.
---

# Verify SeatSwap by driving the real server

SeatSwap's only user surface is its HTTP API (`main.py`, FastAPI). There is no UI; the interactive docs at `/docs` are
generated from the same routes. Verification means: start a real server, send real HTTP requests, read the responses,
and check the database rows they changed.

Every command below runs from the repo root (the folder with `main.py`). In PowerShell:

```powershell
.venv\Scripts\python.exe .claude\skills\verify-seatswap\verify.py <command> ...
```

From Git Bash, prefix `MSYS_NO_PATHCONV=1`, or Git Bash turns route arguments such as `/students` into
`C:/Program Files/Git/students` (the helper refuses those with a message):

```bash
MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe .claude/skills/verify-seatswap/verify.py <command> ...
```

The feature map shortens both forms to `verify.py <command>`.

**Do not** use the guide's `uvicorn main:app --reload` for verification: it writes to the real `seatswap` database's
`public` schema, where the author's own rows live. Never read or print `.env`; the helper loads it without showing it.

## Launch

`launch` keeps running for as long as the server does, so start it where it may keep running, and pick the run id
yourself so you can name it in every later command:

- **Claude Code:** run it as a background task (Bash or PowerShell tool with `run_in_background: true`), then block
  until it is ready from a normal command:

  ```powershell
  .venv\Scripts\python.exe .claude\skills\verify-seatswap\verify.py launch --run-id swaps-1    # run_in_background: true
  .venv\Scripts\python.exe .claude\skills\verify-seatswap\verify.py wait --run swaps-1         # prints READY, or exits 1
  ```

- **A person:** run `launch --run-id swaps-1` in one terminal and drive from a second one.

Don't start the server detached in an ordinary (foreground) command. An earlier version of this helper did that, and the
Claude Code shell tool killed the untracked server process a few commands later, with nothing in the log. The
background task is tracked, so it survives between turns.

Run ids are lowercase letters, digits and dashes, and must be new (`verify.py runs` lists the used ones). Without
`--run-id`, a timestamp id is generated.

What launch does, in order:

1. Picks a free port on 127.0.0.1.
2. Creates the schema `seatswap_verify_<run id>` in the database named by `.env`, loads `schema.sql` and
   `seeds/vit_timetable.sql` into it (`db.load_schema`), and seeds a **sentinel**: student `__VERIFY__`, course
   `__VERIFY__` with two zero-capacity offerings, and one `cancelled` swap request keyed `verify-sentinel-<run id>`.
3. Starts `python -m uvicorn main:app --host 127.0.0.1 --port <port>` with `PGOPTIONS=-c search_path=<schema>`, so every
   connection the server opens uses this run's schema. Server output goes to `evidence\server.log`.
4. Waits up to 30 s until every doctor check passes, prints the run id, base URL, schema, evidence folder and git
   revision, then `READY`, and then keeps serving until cleanup stops the server.

Ready means usable: the server answered a database-backed request (`GET /swap-requests/<sentinel id>`) from **this run's**
schema. If the server dies or never gets ready, launch prints the failing checks and the end of `server.log`, cleans up
after itself, and exits 1 (`wait` then reports the run as cleaned). The newest launch becomes the *current* run, which
commands use when `--run` is omitted. Pass `--run <id>` anyway: it is unambiguous.

Runs are isolated by port and schema, so two can run side by side. When another agent may be running one, always pass
`--run <id>` and never drive a run you did not launch. `verify.py runs` lists runs (`*` marks the current one).

The server does not reload. After editing `main.py`, `trading.py`, `cycles.py`, `db.py`, `ledger.py`, `units.py`, `schema.sql` or
`seeds/vit_timetable.sql`, clean up and launch again; doctor fails with "code unchanged since launch" until you do.

## Doctor

```powershell
.venv\Scripts\python.exe .claude\skills\verify-seatswap\verify.py doctor
```

Read-only. Run it first whenever anything looks off. It checks:

- the run is still `running` (not cleaned);
- the server process is alive;
- the port's listener is the process this run started. `.venv\Scripts\python.exe` is a launcher, so the listener is its
  child; launch records the child's pid;
- `GET /swap-requests/<sentinel id>` returns the sentinel, which proves the server reads this run's schema and not
  `public`;
- `main.py`, `trading.py`, `cycles.py`, `db.py`, `ledger.py`, `units.py`, `schema.sql` and `seeds/vit_timetable.sql` are unchanged since launch.

It prints `OK`/`FAIL` per check and exits 1 if any fails. Do not drive a run that fails doctor; clean it up and relaunch.

## Drive

Send one request per command. The request and response are recorded as evidence.

```powershell
verify.py call POST /students reg_no=21BCE0001 "name=Asha"
verify.py call POST /offerings course_id:=2 "faculty_name=Dr. Rao" slot_code=A1 capacity:=1 --label offering-x
verify.py call GET /swap-requests/3
verify.py call POST /swap-requests/3/cancel
verify.py call DELETE /registrations/1
```

- `key=value` sends a JSON string and `key:=value` sends raw JSON (numbers, `true`, `null`). Ids and capacities need
  `:=`; `reg_no=001` stays the string `"001"`. This form exists because Windows PowerShell 5.1 strips the quotes from
  JSON passed to native programs.
- Quote a whole field that contains spaces: `"faculty_name=Dr. Rao"`.
- The command prints `HTTP <status>`, the JSON body, and the evidence file path. It exits 0 whatever the HTTP status: the
  status is the observation. Read the ids for later steps from the printed bodies; don't assume their values (the
  sentinel takes ids first).

To check side effects, run a read-only query in the run's schema:

```powershell
verify.py db "SELECT id, faculty_name, capacity, seats_taken FROM offerings WHERE slot_code <> '__VERIFY__' ORDER BY id" --label seats
```

The connection is read-only, so an INSERT, UPDATE or DELETE fails. Change data only through HTTP calls.

Routes (the full contract is at `<base url>/docs` while the run is up):

| Method and path | Success | Typical refusals |
|---|---|---|
| `POST /students` `{reg_no, name}` | 201 | 409 duplicate reg_no, 422 empty or unknown field |
| `POST /courses` `{code, title, theory_course_id?}` | 201 | 409 duplicate code, or a theory course that already has a lab course or students, 400 bad theory course |
| `POST /offerings` `{course_id, faculty_name, slot_code, capacity, theory_offering_id?}` | 201 | 400 unknown course, or a lab without its own theory class, 409 duplicate |
| `POST /registrations` `{student_id, offering_id, lab_offering_id?, repeating?}` | 201 | 409 full / already in course, 400 unknown student or offering, or not a complete unit |
| `DELETE /registrations/{id}` | 204 | 404 |
| `POST /swap-requests` `{student_id, from_offering_id, to_offering_id, to_lab_offering_id?, idempotency_key}` | 201 new, 200 retry | 409, 400, 422 |
| `GET /swap-requests/{id}` | 200 | 404 |
| `POST /swap-requests/{id}/cancel` | 200 | 404, 409 executed/expired |

The recipe for each feature is in `features/`. Read `features/README.md` first.

## Evidence

Everything for a run is kept in `%TEMP%\seatswap-verify\<run id>\evidence\` (launch prints the full path):

- `NNN-<label>.json`: one per `call` (method, path, body sent, status, body received) or `db` (query and rows), numbered
  in order, with a timestamp and run id;
- `server.log`: uvicorn's log, one line per request.

Proof standards:

- Drive the real HTTP routes a client would use. Don't insert rows with SQL, call Python functions, or use pytest
  fixtures as a substitute for a request.
- Capture the action and the state after it: the request's response **and** a `db` query (or a follow-up `GET`) showing
  the rows it changed: `seats_taken`, `registrations.offering_id`, `swap_requests.status`.
- For a refusal, capture the status and `detail` message, and show with `db` that nothing changed.
- A response that says `pending` can become `executed` later, when another request closes the cycle. Prove the final
  state with `GET /swap-requests/{id}`, not the creating response.
- When reporting, list the evidence files by feature and sub-feature id, and name any entry point you did not drive.

Single-request driving cannot prove concurrency guarantees (no overbooking under races, swaps atomic under contention).
Those live in `tests/test_concurrency.py`; run them with `.venv\Scripts\python.exe -m pytest tests\test_concurrency.py`.

## Cleanup

```powershell
.venv\Scripts\python.exe .claude\skills\verify-seatswap\verify.py cleanup
```

Stops only the processes this run started, by pid and start time (never by name), then drops `seatswap_verify_<run id>` (it refuses any
schema without that prefix) and marks the run `cleaned`. The background `launch` task then ends by itself with
`server exited with code 1`, which is expected after cleanup. The evidence folder is **kept**; cleanup prints its path and
file count. Run cleanup after every attempt, including failed ones; `verify.py runs` shows anything still `running`.

## Helpers

`verify.py` (next to this file, Python 3 standard library + the project's `psycopg` and `python-dotenv`):

| Command | Purpose |
|---|---|
| `verify.py launch [--run-id ID]` | fresh schema + server on a free port; prints `READY`, then serves until cleanup |
| `verify.py wait [--run ID] [--timeout S]` | block until the run passes doctor (default 60 s); exit 1 otherwise |
| `verify.py doctor [--run ID]` | read-only health check, exit 1 on any failure |
| `verify.py call METHOD PATH [key=str ...] [key:=json ...] [--label L] [--run ID]` | send one request, record it |
| `verify.py db "SELECT ..." [--label L] [--run ID]` | read-only query in the run's schema, record it |
| `verify.py runs` | list runs, their status and whether their server is alive |
| `verify.py cleanup [--run ID]` | stop the run's processes, drop its schema, keep evidence |

Run any of them with `-h` for help. Run state lives in `%TEMP%\seatswap-verify\<run id>\state.json`, and the current run
id in `%TEMP%\seatswap-verify\current`.
