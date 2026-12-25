# How SeatSwap Works

This guide explains the SeatSwap code as it stands after cross-course trades (2026-12-23): register and drop, theory and
lab together, timetable clashes, and trades between up to five students in any courses. Read it with the code open
beside it; functions are named so you can search for them.

**How to use this guide:** read one section, then go and look at the code it describes. If any sentence doesn't
make sense, write your question down: that's the part we'll go over together. Section 9 has things to try
yourself, and section 11 lists the questions you should be able to answer in an interview.

## Contents

1. [The problem and the big picture](#1-the-problem-and-the-big-picture)
2. [How the stack connects](#2-how-the-stack-connects)
3. [The database: `schema.sql`](#3-the-database-schemasql)
4. [Connecting to the database: `db.py`](#4-connecting-to-the-database-dbpy)
5. [The API: `main.py`](#5-the-api-mainpy)
6. [Transactions, savepoints, and locks](#6-transactions-savepoints-and-locks)
7. [Trades: units, circles and the trade lock](#7-trades-units-circles-and-the-trade-lock)
8. [The tests](#8-the-tests)
9. [Try it yourself](#9-try-it-yourself)
10. [Known gaps (honest list)](#10-known-gaps-honest-list)
11. [Glossary and interview questions](#11-glossary-and-interview-questions)
12. [Decisions log](#12-decisions-log)

---

## 1. The problem and the big picture

In VIT's FFCS, swapping faculties with a friend takes two separate steps: you drop your seat, then register for
the other one. Between those steps your old seat is free, and a third student can take it. Then the swap fails
and one of you has no seat.

SeatSwap's goal is to make the swap **atomic**: the whole exchange happens, or none of it does, and no outsider can
take a seat in the middle. Up to five students can trade in one circle, in any courses, and theory and lab move
together (section 7).

### The pieces

```text
  Client                      Your Python code                       Database
 (browser /docs,   HTTP     ┌──────────────────────┐   SQL over   ┌──────────────┐
  tests, curl)  ──────────► │ uvicorn  (web server)│   network    │ PostgreSQL 17│
                JSON        │   └─ FastAPI app     │ ───────────► │  database    │
              ◄──────────── │       main.py        │   psycopg    │  "seatswap"  │
                            │   └─ db.py (connect) │ ◄─────────── │              │
                            └──────────────────────┘    rows      └──────────────┘
```

* **Client:** whatever sends HTTP requests. That could be the interactive `/docs` page in your browser, the tests,
  or later a React frontend.
* **uvicorn:** a web server. It listens on a port (8000), receives raw HTTP requests, and hands them to FastAPI.
* **FastAPI (`main.py`):** reads the request, checks the JSON, calls the right Python function (the *endpoint*),
  and turns the result back into a JSON response.
* **psycopg (`db.py`):** the library that lets Python talk to PostgreSQL. It sends SQL text and gets rows back.
* **PostgreSQL:** stores the data. It also **enforces the rules** (no overbooking, no double registration), so
  even buggy Python code can't break them.

Behind `main.py`, each file has one job:

| File | Its job |
|---|---|
| `main.py` | HTTP: checks the JSON, calls the files below, and turns their answers and refusals into responses |
| `trading.py` | Trade requests: saves, reads, cancels and expires them, and runs a circle when one is found |
| `cycles.py` | Finds the circle. Plain Python, no database |
| `units.py` | Knows which theory and lab go together |
| `ledger.py` | The only code that moves seats |

### What `uvicorn main:app` starts

`main:app` means "in the file `main.py`, find the variable called `app`". uvicorn imports `main.py`, and that
import also imports `db.py`, which loads `.env`. uvicorn then waits for requests. Each request runs one endpoint
function.

Our endpoints are plain `def` functions, not `async def`. FastAPI runs those in a **thread pool**, so several
requests can run **at the same time** on different threads. That matters: it means two students really can hit
"register" for the last seat at the same moment. Locks (section 6) exist because of this.

---

## 2. How the stack connects

### From password file to database connection

```text
.env file  ──load_dotenv()──►  environment variables  ──psycopg.connect()──►  connection
(PGHOST=localhost,             (PGHOST, PGPORT,             reads PG* vars         to PostgreSQL
 PGDATABASE=seatswap, ...)      PGDATABASE, PGUSER,          automatically
                                PGPASSWORD)
```

1. `.env` holds the connection settings, including the password. It's listed in `.gitignore`, so it never reaches
   GitHub. `.env.example` shows which keys are needed, with no real values.
2. `load_dotenv()` (in `db.py`) copies each line of `.env` into the process's **environment variables**: named
   values any program can read.
3. `psycopg.connect()` (in `db.py`) is called with no host, user, or password. That works because PostgreSQL's
   client library looks for environment variables named `PGHOST`, `PGUSER`, `PGPASSWORD`, and so on by itself.
   That's why the keys in `.env` have exactly those names.

The benefit: there's no password anywhere in the code, and the same code works on any machine that has its own
`.env`.

### What each package in `requirements.txt` does

| Package | What it does | Why we need it |
|---|---|---|
| `fastapi` | Web framework: routes URLs to functions, checks JSON, generates `/docs` | The API layer |
| `uvicorn` | Web server that runs the FastAPI app | FastAPI can't listen on a port by itself |
| `psycopg[binary]` | PostgreSQL driver for Python. `[binary]` includes a prebuilt C library, so nothing needs compiling on Windows | Talking to the database |
| `psycopg-pool` | Keeps database connections open and lends them to requests | Opening one took about 64 ms, longer than most requests need it |
| `python-dotenv` | Loads `.env` into environment variables | Keeps secrets out of code |
| `pytest` | Test runner: finds `test_*` functions and runs them | Automated tests |
| `httpx2` | HTTP client library. FastAPI's `TestClient` uses it to send requests straight to the app without a real network | Testing endpoints |

(`pydantic`, which checks request data, isn't listed because it comes with `fastapi`.)

Every version is **pinned** (`==`), so everyone who installs gets exactly the same versions. A surprise upgrade
can't break the project.

---

## 3. The database: `schema.sql`

The idea behind this file is in its first comment: *the database itself refuses to overbook a seat or
double-register a student.* Python code has bugs, and several requests run at once. PostgreSQL checks the rules
on **every** change, no matter which code made it.

### The tables and how they connect

```mermaid
erDiagram
    students ||--o{ registrations : "holds"
    courses  ||--o{ offerings     : "has"
    courses  ||--o{ registrations : "for"
    offerings ||--o{ registrations : "fills a seat in"
    students ||--o{ swap_requests : "makes"
    offerings ||--o{ swap_requests : "from / to"

    students {
        bigint id PK
        text reg_no UK
        text name
    }
    courses {
        bigint id PK
        text code UK
        text title
        bigint theory_course_id FK "only on a lab course"
    }
    offerings {
        bigint id PK
        bigint course_id FK
        text faculty_name
        text slot_code
        int capacity
        int seats_taken
        bigint theory_course_id FK "only on a lab"
        bigint theory_offering_id FK "only on a lab"
    }
    registrations {
        bigint id PK
        bigint student_id FK
        bigint course_id FK
        bigint offering_id FK
        timestamptz created_at
    }
    swap_requests {
        bigint id PK
        bigint student_id FK
        bigint from_offering_id FK
        bigint from_lab_offering_id FK "or null"
        bigint to_offering_id FK
        bigint to_lab_offering_id FK "or null"
        swap_status status
        text idempotency_key UK
        timestamptz created_at
        timestamptz updated_at
    }
```

(PK = primary key, FK = foreign key, UK = unique. `||--o{` means "one to many".)

### Table by table

**`students`**: one row per student.
* `id BIGSERIAL PRIMARY KEY`: PostgreSQL picks the id itself (1, 2, 3, ...). `BIGSERIAL` is an auto-counting
  64-bit integer.
* `reg_no TEXT NOT NULL UNIQUE`: two students can't share a registration number. *Bug prevented:* duplicate
  student records.

**`courses`**: one row per course, such as CS101. `code` is unique for the same reason.
* `theory_course_id` is set only on a lab course, and names its theory course (BCSE303P → BCSE303L). It is unique, so
  a theory course has at most one lab course.

**`offerings`**: one row per *(course, faculty, slot)*, meaning one section you can pick in FFCS.
* `course_id ... REFERENCES courses(id)` is a **foreign key**: every offering must belong to a course that exists.
  *Bug prevented:* offerings for courses that don't exist.
* `capacity INT NOT NULL CHECK (capacity >= 0)`: no negative capacity.
* `seats_taken INT NOT NULL DEFAULT 0`: a counter of how many seats are filled. We keep a counter instead of
  counting registrations each time, because checking and changing one number in one row is fast, and we can
  lock that row (section 6).
* `UNIQUE (course_id, faculty_name, slot_code)`: the same section can't be created twice. Two *different*
  faculties may teach the same course in the same slot, as happens in FFCS.
* `UNIQUE (id, course_id)`: this looks pointless, since `id` alone is already unique. It exists only so that
  `registrations` can point at the pair `(id, course_id)`. See the composite foreign key below.
* `CHECK (seats_taken >= 0 AND seats_taken <= capacity)`: **the most important line in the schema**. No change
  can ever leave an offering overbooked or below zero. *Bug prevented:* overbooking, even if the Python code is wrong.

* `theory_offering_id` and `theory_course_id` are set only on a lab: the theory class it goes with, and that class's
  course. One foreign key says "this is my course's theory course", the other "that class is in this course". They share
  `theory_course_id`, so together they allow only a class of the right course. *Bug prevented:* a lab of BCSE303 tied to a
  MATH201 class.

**`registrations`**: "this student holds a seat in this offering".
* `UNIQUE (student_id, course_id)`: a student holds **at most one offering per course**. *Bug prevented:* a student
  sitting in two sections of CS101 at once.
* `FOREIGN KEY (offering_id, course_id) REFERENCES offerings(id, course_id)`: a **composite foreign key**. The pair
  (offering, course) in a registration must match a real offering *and its real course*. *Bug prevented:* a
  registration that claims course CS101 but points at a MATH201 offering. Without this, the
  `UNIQUE (student_id, course_id)` rule could be dodged by lying about `course_id`.
* `created_at TIMESTAMPTZ DEFAULT now()`: when the registration happened. Filled in automatically.

**`swap_status`**: an **enum**, a type that only allows the listed values: `pending`, `executed`, `cancelled`,
`expired`. A typo like `'excuted'` is rejected.

**`swap_requests`**: used by the swap endpoints (section 7). Each row means "I hold this unit, I
want that one". A unit is an offering, plus its lab if it has one.
* `idempotency_key TEXT NOT NULL UNIQUE`: the client attaches a unique key to each request. If the network fails
  and the client sends the same request again, the second insert breaks the UNIQUE rule, so the request can't be
  applied twice. *Bug prevented:* double execution on retry.
* `CHECK ((from_offering_id, from_lab_offering_id) IS DISTINCT FROM (to_offering_id, to_lab_offering_id))`: you can't ask
  to swap a unit for itself, but you can ask for the same theory class with another lab. `IS DISTINCT FROM` is `<>` that
  also works when a value is null.

**Indexes** (the last lines of the file) work like a book's index: they let PostgreSQL find rows without
scanning the whole table.
* `idx_swap_pending` speeds up finding the pending requests, which every new trade request does.
* `idx_registrations_offering` speeds up "who is in offering X?".
* `uq_swap_one_pending` is a *unique* index, so it's also a rule: one pending swap request per student per
  offering given up. Section 7.7 explains it.

---

## 4. Connecting to the database: `db.py`

```python
load_dotenv(Path(__file__).with_name(".env"), interpolate=False)
```
* `Path(__file__)` is the path of `db.py` itself. `.with_name(".env")` means "the file `.env` in the same folder".
  So `.env` is found no matter which folder you run Python from.
* `interpolate=False`: don't treat `$` in values as variables. A password containing `$` stays exactly as written.
* This line runs **once**, when `db.py` is first imported.

```python
def get_connection() -> psycopg.Connection:
    return psycopg.connect(connect_timeout=5)
```
* Opens a new connection using the `PG*` variables. If PostgreSQL doesn't answer within 5 seconds, it gives up
  with an error instead of hanging forever.
* `-> psycopg.Connection` is a **type hint**: documentation for humans and editors. Python doesn't enforce it.
* The tests and scripts use this. The running app borrows connections from a pool instead.

**`make_pool()`** creates the **connection pool**: at most 30 open connections that requests borrow and return, like
library books. The first version opened a new connection for every request. The Week 4 load test showed two problems with
that: it was slow, and a crowd of requests went past PostgreSQL's limit of 100 connections, so students got a `500`.

**`Slots(count)`** is a waiting line: at most `count` requests get past it at once. The pool needs one in front of it.
FastAPI has about 40 worker threads. If 40 requests waited *inside* the pool, they would use up every thread, and the
requests that hold the connections could never finish and return them. (With the waiting lines switched off, the tests
hang.) A request waiting in `Slots` holds no thread and no connection.

If PostgreSQL can't be reached, a request gives up after 10 seconds and gets a `503` ("try again shortly"). The pool waits
longer and longer between its own tries, so `reconnect_timeout=5` makes it start over after 5 seconds. With the default of
5 minutes, requests could keep failing long after PostgreSQL was back.

```python
if __name__ == "__main__":
```
* This block runs only when you start the file directly (`python db.py`), not when another file imports it. It's
  a quick "can I reach the database?" check that prints the tables in the database.

---

## 5. The API: `main.py`

### 5.1 Request and response models (Pydantic)

```python
class InputModel(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, str_min_length=1, extra="forbid")

    @field_validator("*")
    @classmethod
    def no_nul(cls, value): ...
```

A **model** describes what a JSON body must look like. FastAPI uses it to check every incoming request
**before** your function runs. If the check fails, FastAPI replies `422 Unprocessable Entity` and your function
never runs.

`InputModel` is the shared base, so every input model gets four rules:
* `str_strip_whitespace=True`: `"  Dr. Rao "` becomes `"Dr. Rao"`. Without it, `"A1"` and `"A1 "` would count
  as different slots.
* `str_min_length=1`: empty strings (including `"   "` once trimmed) are rejected.
* `extra="forbid"`: unknown fields are rejected. This matters: `RegistrationCreate` has no `course_id`, so a
  client **can't** send its own `course_id`. The server works out the course from the offering. If a client could
  send one, it could lie about it.
* `no_nul` refuses text containing the invisible NUL character, which PostgreSQL can't store.

Text also has a longest length (`Code` 50, `Text` 200 characters) and `capacity` a largest value. Without these limits,
input the database can't store ended in a `500`, which blames the server for the client's mistake.

`Field(gt=0)` means "greater than 0" and `Field(ge=0)` means "greater than or equal to 0". IDs start at 1, so 0 or
negative IDs are rejected straight away.

Each `XCreate` model is the **input**, and the model `X` that inherits from it adds `id` and other
server-decided fields for the **output**. Writing `def create_student(...) -> Student` tells FastAPI to shape and
check the response using `Student`.

### 5.2 The database dependency: `DbConn`

```python
def get_db(request: Request, _: Annotated[None, Depends(db_slots, scope="function")]):
    with request.app.state.pool.connection() as conn:
        yield conn

DbConn = Annotated[psycopg.Connection, Depends(get_db, scope="function")]
```

This is **dependency injection**. When an endpoint has the parameter `conn: DbConn`, FastAPI calls `get_db()`
for you and passes in the connection. The endpoint never opens or closes connections itself.

Because `get_db` uses `yield`, it runs in two halves:

1. **Before the endpoint:** wait for a turn (`db_slots`), borrow a connection and hand it over (`yield conn`).
2. **After the endpoint:** the `with` block ends. It does one of two things:
   * **commits** (makes the changes permanent) if no error happened, or
   * **rolls back** (undoes everything) if an error happened, including the `HTTPException` our code raises for
     409/400/404.

   Then the connection goes back to the pool for the next request.

`scope="function"` means step 2 happens **before the response is sent**, not after. So the client only gets
`201 Created` once the data is actually committed. If the commit failed, the client would see an error instead
of a false "success".

So: **one request = one connection = one transaction.** A request either fully happens or fully doesn't.

### 5.3 Endpoints for creating things: "let the database decide"

`POST /students`, `POST /courses` and `POST /offerings` (`create_student` and so on in `main.py`) all follow
one pattern:

```sql
INSERT INTO students (reg_no, name)
VALUES (%s, %s)
ON CONFLICT (reg_no) DO NOTHING
RETURNING id
```

* `%s` are **placeholders**. psycopg sends the values *separately* from the SQL text, so a name like
  `'); DROP TABLE students; --` is stored as a strange name and never runs as SQL. This is how you prevent
  **SQL injection**. Never build SQL by pasting strings together.
* `ON CONFLICT (reg_no) DO NOTHING`: if the `reg_no` already exists, skip the insert quietly instead of raising
  an error.
* `RETURNING id`: send back the new row's id. If the insert was skipped, there's **no row**, so
  `.fetchone()` returns `None`, and we answer `409 Conflict`.

**Why not "first SELECT to check if it exists, then INSERT"?** Two requests could both run the SELECT, both see
"not there", and both insert. That's a race condition. With `ON CONFLICT` the **database** decides, in one atomic
step, using the UNIQUE rule. That's what "let the database decide" means.

`POST /offerings` also has to handle a `course_id` that doesn't exist, and to check that a lab names a theory class of the
right course (`theory_course_for`). These checks *do* read first and insert second. That is safe here because courses and
offerings are never deleted, and their links never change, so what was read is still true at the insert. The foreign keys
are the backup.

`POST /courses` can break a second UNIQUE rule: the theory course may already have a lab course. PostgreSQL then raises
`UniqueViolation`, which we catch and answer with `409`. The INSERT is wrapped in `with conn.transaction():` so the failed
statement is cleanly undone (section 6.2 explains why).

`raise HTTPException(...) from None`: `from None` hides the original database error from the error printout.
It's tidiness only.

### 5.4 `POST /registrations`: register (`create_registration`, `ledger.place`)

The route asks `units.chosen_unit` which offerings the student is taking (a theory class and its lab, or a single
offering; section 7.2), hands that unit to `ledger.place`, and turns the result into a `Registration`. The seats are the
job of **the registration ledger** (`ledger.py`), the only code that creates, moves or deletes registrations or
changes `seats_taken`. The ledger knows nothing about HTTP: when it refuses (offering full, student unknown...)
it raises its own error, such as `ledger.OfferingFull("Offering is full")`, and one exception handler in
`main.py` (`ledger_error`) turns each kind into its status code with the message as `detail`. By the time that
handler runs, FastAPI has already passed the error through `get_db`, so the request's transaction is rolled back.

Step by step, inside `place`:

1. **Take a seat in each offering of the unit, lowest id first, but only if one is free**, in a single statement each:
   ```sql
   UPDATE offerings SET seats_taken = seats_taken + 1
   WHERE id = %s AND seats_taken < capacity
   RETURNING course_id
   ```
   If the offering is full (or doesn't exist), no row matches and nothing changes. `RETURNING course_id`
   also gives us the offering's course, so the client never has to send it.
2. **No row came back?** Check whether the offering exists at all. If not: `UnknownOffering` → `400 Offering
   does not exist`. If it does: `OfferingFull` → `409 Offering is full`.
3. **Insert the registrations**, each with its course from step 1.
4. **The insert fails?**
   * `UniqueViolation`: the student already holds an offering in this course → `AlreadyInCourse` → `409`.
   * `ExclusionViolation`: the offering's class times overlap a class the student already has → `Clash` →
     `409` (section 6.5).

   An unknown student is caught just before the insert, when `place` locks the student's row and finds none:
   `UnknownStudent` → `400`.

   In every case the seats taken in step 1 must be given back. With a unit that includes "the theory had a seat, but the
   lab was full". That's the job of `with conn.transaction():`,
   which wraps steps 1–3. An error inside the block undoes **every** seat change and insert. They succeed
   or fail together.

For a repeater the route checks one more thing: that they don't already hold the *other* part of the course. It checks
**after** `place`, while the student's row is still locked. If two requests, one for each part, arrive together, the second
one waits for that lock and then sees what the first one took. Checking before `place` would let both pass.

```mermaid
sequenceDiagram
    participant C as Client
    participant F as FastAPI
    participant E as create_registration
    participant L as ledger.place
    participant P as PostgreSQL
    C->>F: POST /registrations {"student_id": 1, "offering_id": 7}
    F->>F: Validate JSON with RegistrationCreate (else 422)
    F->>E: call with conn (from get_db)
    E->>L: place(conn, 1, (7,))
    L->>P: SAVEPOINT (with conn.transaction())
    L->>P: UPDATE offerings ... WHERE id=7 AND seats_taken < capacity
    P-->>L: course_id (and row 7 is now LOCKED)
    L->>P: INSERT INTO registrations ...
    P-->>L: new id
    L->>P: RELEASE SAVEPOINT
    L-->>E: [Placement(registration_id, course_id, offering_id)]
    E-->>F: Registration(...)
    F->>P: COMMIT (get_db cleanup, lock released)
    F-->>C: 201 Created + JSON
```

### 5.5 `DELETE /registrations/{id}`: drop (`drop_registration`, `ledger.remove`)

Theory and lab are dropped together, whichever of the two registrations was named. The route:

1. Takes the **shared trade lock** (section 7.6). Until this transaction ends no trade can run, so nothing it reads next can
   be moved. Other drops can still run beside it.
2. Finds the whole unit with `units.held_unit`. Nothing there? `404`.
3. Calls `ledger.remove` with the registration ids of the unit.
4. Cancels the student's pending trade requests that give up this unit (`trading.cancel_for_dropped_unit`). The
   route makes this call, not `remove`, on purpose: the ledger knows nothing about trade requests, so any booking system
   could use it.

Inside `remove`:

1. Lock the offerings, lowest id first. The result of that query is never used: the lock is the point.
2. `DELETE ... RETURNING student_id, offering_id`. If it finds fewer rows than asked for, another request dropped them while
   we waited: `RegistrationNotFound` → `404`, and nothing is changed.
3. Give each seat back: `UPDATE offerings SET seats_taken = seats_taken - 1`. All of this runs in a savepoint, so it
   succeeds or fails together.

Why lock the offerings before touching the registrations? Register also takes offerings first, then registrations.
Keeping the same order everywhere prevents deadlocks (section 6.4).

Why give the seat back last? An earlier version gave it back *before* the delete, and undid that if the delete
found nothing. When two drops of the same registration raced for the offering's last seat, the second one
computed `0 - 1`, the CHECK constraint refused it, and the client got a 500. Section 10 has the full story.

`204 No Content` means "success, nothing to send back".

---

## 6. Transactions, savepoints, and locks

These are the core ideas of the whole project. Everything in Week 2 and 3 builds on them.

### 6.1 Transaction

A **transaction** is a group of SQL statements that is all-or-nothing:
* `COMMIT`: every change becomes permanent, at once.
* `ROLLBACK`: every change is undone, as if it never happened.

Other connections never see half of a transaction.

### 6.2 Savepoint, and what `with conn.transaction():` really does

psycopg's `with conn.transaction():` behaves in one of two ways:
* If **no transaction is running yet** on this connection, it starts a real one: `BEGIN` on entry, then `COMMIT`
  at the end (or `ROLLBACK` on error).
* If **a transaction is already running**, it creates a **savepoint**: a bookmark inside the bigger transaction.
  On error it rolls back **only to the bookmark**. The work done before the bookmark survives, and the
  connection stays usable.

Both cases happen in this project:
* In `trading.ask` (`POST /swap-requests`), the block is the first thing the request does, so it's a real `BEGIN ... COMMIT`.
* In `create_registration`, a SELECT runs first and has already started a transaction, so the block is a savepoint.
* In the **tests**, every request runs inside the test's own outer transaction (section 8), so these blocks are
  always savepoints. That's why the test can keep querying after a failed request.

**Why use the block at all, if the whole request rolls back on error anyway?** Honestly, in the running app the
request-level rollback (section 5.2) would also give the seat back. The block makes "these statements succeed or
fail together" a property **of the function itself**, so it stays correct even when the caller catches the error
and keeps using the connection. The tests do exactly that, and so does a trade that catches a clash.

### 6.3 Row locks: two students, one last seat

When an `UPDATE` changes a row, PostgreSQL **locks** that row until the transaction ends. Any other transaction
that tries to update the same row **waits**.

Offering 7 has `capacity = 1` and `seats_taken = 0`. Asha and Ravi click register at the same moment:

| Time | Asha's request | Ravi's request |
|---|---|---|
| t1 | `UPDATE ... WHERE id=7 AND seats_taken < capacity` → 0 < 1 is true, sets seats to 1, **locks row 7** | |
| t2 | | Same `UPDATE` on row 7 → **waits** for Asha's lock |
| t3 | `INSERT` registration, `COMMIT` → lock released | (still waiting) |
| t4 | | Wakes up. PostgreSQL **re-checks the WHERE against the newest row**: 1 < 1 is false. No row matches |
| t5 | | `seat is None` → offering exists → **409 Offering is full** |

Three things make this safe:
1. The check (`seats_taken < capacity`) and the change (`+ 1`) are in **one statement**. A separate
   "SELECT, then UPDATE" would let both requests read 0 before either writes.
2. The **row lock** makes the second request wait instead of acting on stale data.
3. After waiting, PostgreSQL **re-evaluates the WHERE condition** on the latest version of the row (default
   isolation level, `READ COMMITTED`).

And if all three somehow failed, the `CHECK (seats_taken <= capacity)` would still reject the change. That's
**defense in depth**.

### 6.4 Deadlocks and lock order

A **deadlock** happens when two transactions wait for each other forever:
* T1 locks row A, then wants row B.
* T2 locks row B, then wants row A.
* Neither can move. (PostgreSQL detects this after about a second and kills one of them with an error.)

The standard cure is to **always take locks in the same order**. Everyone uses this one:

> trade lock → the wanted course → offerings (lowest id first) → students (lowest id first) → registrations

| Action | Trade lock | Offerings | Students |
|---|---|---|---|
| Register | none | the 1 or 2 it takes seats in | the student |
| Drop | shared | the 1 or 2 it gives back | none |
| Create a trade request | exclusive | none | everyone in the circle |
| Cancel a trade request | exclusive | none | none |

Two requests can wait on each other, but never in a circle.

A concrete case: suppose drop deleted the registration *before* locking the offering. A student dropping and
re-registering for the same offering at the same moment could then deadlock:

| | Drop | Register |
|---|---|---|
| 1 | `DELETE` registration → locks the registration row | |
| 2 | | `UPDATE offerings` → locks the offering |
| 3 | | `INSERT` registration → same student and course, so the UNIQUE check waits for the drop |
| 4 | `UPDATE offerings` → waits for the register | |

That's why drop locks the offerings first, even though it never uses the result of that query.

"Lowest id first" matters as soon as someone locks two rows of a kind. If one student registers for `(theory, lab)` and
another request locked `(lab, theory)`, each could hold one and wait for the other. Sorted by id, both go for the same row
first, and the second one simply waits.

### 6.5 Timetable clashes: the database refuses them

No student may have two classes at the same time. Slot names can't decide that: A1 and L1+L2 are different names,
but both cover Monday 08:00. So the check compares real times.

**How the times are stored.** A class time is a range of minutes since Monday 00:00. Monday 08:00-08:50 is
`[480, 530)`. The `)` means 530 itself is not included, so a class ending at 08:50 doesn't clash with one starting
at 08:50.

* `slot_meetings` is the timetable: the times of each slot. A1 has two rows, because it meets twice a week.
* `offering_meetings` is a view that splits `'A1+TA1'` at the `+` and looks up the times of each piece.
* `registration_meetings` holds a copy of the class times of every registration. The ledger writes it.

**The rule** is one line on `registration_meetings`:

```sql
EXCLUDE USING gist (student_id WITH =, minutes WITH &&)
```

Read it as: "refuse a row if another row has the same student **and** an overlapping time" (`&&` means overlaps).
It is like `UNIQUE`, but with "overlaps" in place of "equals". The `btree_gist` extension lets one constraint mix
the two.

**Why not check in Python?** Two requests for the same student in different courses share no offering, so the
offering locks don't make them wait for each other. Both would look at the timetable, see no clash, and both would
register. This is called **write skew**. The constraint sees both rows, so only one can be saved.

**Why is there a lock on the student as well?** PostgreSQL inserts the row first and checks the constraint second.
Two inserts at the same moment can each find the other's row and wait for it: a deadlock. In a probe of
two simultaneous registers this happened in 22 of 2,031 races, and one student got a `500`. Now `place` and
`rotate` lock the student's row before writing times, so the second request waits, then gets a clean `409`. The same
probe then ran 4,000 races with no deadlock. The constraint is what keeps the data right; the lock only turns a
crash into a proper answer.

**Clashes in swaps** are caught at three points:

1. **When the request is made.** If any part of the wanted unit overlaps something the student *keeps* → `409`. The unit
   they are giving up doesn't count.
2. **When a cycle is found.** `expire_unusable` checks the requests in it. One that clashes with something the student
   registered for since asking is expired, and the search runs again without it.
3. **When moving.** A student can still register a clashing course between points 2 and 3, because registering doesn't
   take the trade lock. Then the constraint refuses the move, `rotate` undoes the whole cycle, and the search runs
   again without that student's request.

**How it is tested.** One student registers for 10 clashing courses at once: exactly one succeeds. With the
constraint removed on purpose, all 10 succeed, so the test does catch the bug. Another test races 10 swaps against
10 registrations that clash with them: each student ends up with one or the other, never both.

---

## 7. Trades: units, circles and the trade lock

Asha has a seat she would give up, and wants a different one. So do Ravi and Meera. This section explains how SeatSwap
finds a set of students whose wishes fit together, and moves them all at once. The code is `ask`,
`pending_requests`, `expire_unusable` and `execute_cycle` in `trading.py`, `find_cycle` in `cycles.py`, `units.py`, and `rotate` in
`ledger.py`. The routes in `main.py` only pass the request on. Like the ledger, `trading.py` knows nothing about HTTP: it raises
its own errors (`TradeError`), and `trade_error` in `main.py` turns each kind into a status code.

A trade can be for another faculty, another slot, another subject in the same slot, or another subject and slot. The
code has no special case for any of them: each is just "I hold this, I want that".

### 7.1 The key idea: a trade never frees a seat

Say Asha holds X and wants Y, and Ravi holds Y and wants X. In one transaction, Asha's registration moves to Y and
Ravi's to X. `seats_taken` never changes: X loses Asha and gains Ravi, and Y loses Ravi and gains Asha. That gives two
properties:
* **No seat is ever free**, not even for a moment, so there is no window for a third student. That's the FFCS
  problem this project exists to solve.
* **Full offerings can trade**, which is the normal case in FFCS.

Compare it with "drop X, then register Y", which is how FFCS works today. The drop frees a seat that anyone can
take. And if both offerings are full, the register fails because Y is still full, so the trade can never work
that way at all.

### 7.2 Units: theory and lab move together

At VIT a student picks a theory class and then one of the labs tied to it. Taking only one of the two isn't allowed,
unless they passed the other part before. In the database they are two offerings, each with its own seats:

```text
BCSE303L  Dr. P   B1+TB1     70 seats   theory
BCSE303P  Dr. P   L39+L40    35 seats   lab, tied to Dr. P's theory class
BCSE303P  Dr. S   L41+L42    35 seats   lab, tied to Dr. P's theory class
```

A **unit** is what a student takes, drops or trades as one thing. In Python it is a tuple of offering ids:
`(theory, lab)`, or `(offering,)` for a course with one part.

| Who | Registers with | Unit |
|---|---|---|
| Fresh student, or one who failed both parts | `offering_id` = theory, `lab_offering_id` = one of its labs | `(theory, lab)` |
| Anyone, in a one-part course | `offering_id` | `(offering,)` |
| Repeater, who failed one part | `offering_id` = that part, `repeating: true` | `(theory,)` or `(lab,)` |

* **The links.** A lab course has a `theory_course_id`, and a lab offering has a `theory_offering_id`. Two foreign keys
  that share a column make sure a lab can't be tied to a class of some other course.
* **Who knows the rules.** `units.py` decides which offerings make a unit. The ledger only sees a tuple and does all of
  it or none of it: if the lab is full, the theory seat goes back too.
* **Dropping either part drops both** (`held_unit` finds the other one).
* **A repeater can only trade for the same part of the same course.** If a full student took a repeater's theory seat, the
  lab seat that student gave up would be left free. So only another repeater can take that seat, and any other request
  is refused at once instead of waiting forever.
* **`repeating` is trusted.** The college's system knows the results; SeatSwap doesn't.

### 7.3 The API

```text
POST /swap-requests   {"student_id", "from_offering_id", "to_offering_id", "to_lab_offering_id", "idempotency_key"}
GET  /swap-requests/{id}
POST /swap-requests/{id}/cancel
```

`to_lab_offering_id` is needed only when the wanted course has a lab. `from_offering_id` is the theory class if the
student holds both parts; the server looks up their lab and shows it as `from_lab_offering_id`. Asking for the same
theory class with another lab is a normal trade: it changes the lab group.

| Answer | When |
|---|---|
| `201`, status `pending` | Saved; no circle can be made yet |
| `201`, status `executed` | Saved, and it completed a circle, so everyone in it has moved |
| `200` | A retry: this idempotency key was already used for the same request, so the stored one comes back |
| `409` | The student doesn't hold `from`, already has a pending request from it, already holds the wanted course, would have a clash, or used the key for a *different* request |
| `400` | `to` doesn't exist, isn't a complete unit, is what the student already holds, or isn't allowed for a repeater |
| `422` | Invalid input, including `from == to` with no lab, and any attempt to set `status` |

```mermaid
stateDiagram-v2
    [*] --> pending: POST, no circle yet
    [*] --> executed: POST, completes a circle
    pending --> executed: a later request completes a circle
    pending --> expired: it can't run any more (7.5)
    pending --> cancelled: POST .../cancel, or the student dropped the unit
```

### 7.4 Finding a circle

Draw every unit as a dot, and every pending request as an arrow from the unit held to the unit wanted. A set of trades
that fits together is a **circle** of arrows:

```mermaid
flowchart LR
    X["Dr. Rao, CS101"] -- Asha --> Y["Dr. Iyer, CS101"]
    Y -- Ravi --> Z["(theory, lab) of BCSE303"]
    Z -- Meera --> X
```

Everyone moves along their arrow, so every offering loses as many students as it gains. A two-way swap is a circle of
two. Both parts of a unit must match: someone giving up Dr. P's theory with lab L39 can't satisfy a request for it with
lab L41.

`find_cycle` looks for the **shortest** circle through the new request, with at most 5 students, and prefers older
requests among equally short ones. It is plain Python and doesn't touch the database.

**No student twice.** A student may have two requests pending, such as CS101 → MA101 and PHY101 → ENG101, but may appear
only once in a circle. This rules out a plain breadth-first search, which remembers just *one* way to reach each dot: if
that way uses Asha and she is needed again later, the search gives up, though another way without her may exist. The
student would see `pending` and nobody would notice the bug. So `find_cycle` works in three steps:

1. **Drop arrows that can't matter.** If 200 students want the same trade, only the oldest 5 are kept. The rest of a
   circle has at most 4 people, so one of those 5 is always unused.
2. **Measure distances.** Work backwards from the start to find how many arrows each dot is from it at best.
3. **Try lengths in order: 2, 3, 4, 5.** For each one, walk the arrows, skipping students already in the path and dots
   that are too far away for the steps left. The first circle found is the shortest.

A test compares it with a brute-force search on 400 small random graphs.

### 7.5 What `POST /swap-requests` does, step by step

Everything below runs in **one transaction**. If any step fails, no request is saved and nobody moves.

1. **Take the trade lock** (7.6). From here until the end, no other trade request, cancel or drop can run.
2. **Look up the idempotency key.** If it was used before: the same request gets the stored one back (`200`); a
   different request gets `409`. This comes *before* validation on purpose. If Asha's trade has executed and
   her app retries it, she no longer holds X. Validating first would answer "you don't hold X" (`409`) to a
   request that actually succeeded.
3. **Validate**: find the unit the student holds, check that they want a complete unit, that they don't already hold
   that course, and that it doesn't clash with anything they keep.
4. **Insert** the request as `pending`.
5. **Find a circle** among the pending requests (7.4). None? The request stays `pending`.
6. **Expire requests in it that can't run** (`expire_unusable`): the student no longer holds exactly that unit, has
   registered for something that clashes, or has got a class of the wanted course some other way. If any did, go back to
   step 5 without them. Step 3 and this step use the same SQL conditions, written once (`CLASHES`, `HOLDS_WANTED_COURSE`).
7. **Move everyone** (`ledger.rotate`) and mark the requests `executed`.

`rotate` first checks that the moves are *balanced*: every single offering is given up exactly as often as it is taken.
For each student it then removes the old class times, moves the registrations, and saves the new times. A move inside a
course keeps the registration's id. A move into another course makes a **new registration with a new id**. Otherwise a
drop sent just before the trade could arrive just after it and delete the class the student had traded for. Now that
drop gets a `404`.

Between steps 6 and 7 a student can still register for some other class, because registering doesn't take the trade
lock. If that makes a move impossible, the database refuses it (section 6.5) and `rotate` undoes the whole circle. Then
steps 5 to 7 run again: the request that can't run is expired, and another circle may work. Stopping at the first failure
was a real bug, found in review: if Ben wanted the same seat as the student who failed, he and the new request completed each
other, but both stayed `pending`, and no later search would ever have looked at the two of them again.

### 7.6 The trade lock

All trades share **one lock for the whole system**, `ledger.lock_trades`. It is a PostgreSQL **advisory lock**: a lock on a
number we choose instead of on a row. It is released when the transaction ends.

It has two strengths. **Exclusive** means nobody else may hold it at all. **Shared** means others may hold it too, as long
as they also asked for shared.

| Action | Trade lock | Why |
|---|---|---|
| Create a trade request | exclusive | One at a time, so two requests that complete each other can't miss each other |
| Cancel a trade request | exclusive | A request can't be cancelled while a circle is using it |
| Drop | shared | Drops run side by side, but a trade can't move a registration that is being dropped |
| Register | none | Registering never waits for a trade request to search |

Here are Asha and Ravi asking at the same moment:

```mermaid
sequenceDiagram
    participant A as Asha (X→Y)
    participant P as PostgreSQL
    participant R as Ravi (Y→X)
    A->>P: take the trade lock
    R->>P: take the trade lock ... waits for Asha
    A->>P: insert request (pending), no circle found
    A->>P: COMMIT (lock released)
    P-->>R: lock granted
    R->>P: insert request, finds Asha's committed request
    R->>P: move both students, mark both executed
    R->>P: COMMIT
```

| Problem | Without the lock | With it |
|---|---|---|
| **Missed match** | Neither can see the other's uncommitted request, so both stay `pending` forever. Nothing crashes; the bug is silent. | The second one waits, then sees the first one's request. |
| **Double claim** | Two requests both pick Asha's as their partner. | They run one at a time, so the second sees hers is already `executed`. |
| **Cancel during a trade** | A student is told "cancelled" and is moved anyway. | The cancel waits, then answers `409`. |

**Why one lock, and not one per course?** An earlier version locked the offerings of one course, which was enough while a
swap stayed inside a course. Now a circle can pass through any course, and we only know which ones after searching. If we
locked just the courses of the two units, two halves of one circle could search at the same time and miss each other.

**The cost** is that trade requests run one at a time, so there is a limit on how many fit in a second: about 225 with
nothing pending, 125 with 500 pending and 90 with 2,000, on the author's laptop (section 8.5).

**Registering doesn't take the lock, but it used to wait anyway.** Registers and trades share the server's threads and
connections, and trades waiting for the lock used them all up. With 60 pairs trading, only 9 registrations got through in
10 seconds. Now at most 4 trade requests go in at once (`trade_slots`) and the rest wait outside, holding nothing. They
lose nothing by it, since they run one at a time anyway.

**Do less while holding the lock.** Everyone who trades is waiting for it. An earlier version checked *every* pending
request before each search, which took most of the time. Now it searches first and checks only the circle it found. So a
request that can't run may show `pending` for a while, but it is always checked before it could be used.

**Why a trade locks no offerings.** It never changes `seats_taken`. A student registering at the same moment sees a full
class stay full.

### 7.7 One pending request per unit: the partial unique index

```sql
CREATE UNIQUE INDEX uq_swap_one_pending ON swap_requests (student_id, from_offering_id)
    WHERE status = 'pending';
```

A normal `UNIQUE` applies to every row. A **partial** unique index only counts rows that match its `WHERE`.
Here, a student can't have two *pending* requests giving up the same unit. Finished requests (`executed`, `cancelled`,
`expired`) stay as history and don't block new ones. Without the `WHERE`, an old expired X→Y request would stop Asha from
ever asking to trade X again.

She can have a request pending for each of her courses. If two of them want the same course, the first to run wins and the
next search expires the other.

### 7.8 How trades are tested

| File | What it checks |
|---|---|
| `tests/test_cycles.py` | The search alone, without a database, including the comparison with brute force |
| `tests/test_units.py` | Links between labs and theory, and registering and dropping both |
| `tests/test_ledger.py` | Moving units: all or nothing, balanced, seat counts unchanged |
| `tests/test_swap_requests.py` | The API, one request at a time: each kind of trade, every refusal, retries, expiry, cancel |
| `tests/test_concurrency.py` | Many requests at once (section 8.3) |

The most important concurrency tests for trades:

| Test | What it shows |
|---|---|
| `test_opposite_cross_course_requests_never_miss_each_other` | 10 students go (theory, lab) → another course and 10 the reverse, all at once and all full. All 20 execute. |
| `test_outsiders_cannot_take_a_seat_during_a_cross_course_trade` | 28 outsiders try for the theory, the lab, both, or the other course during a trade. All get `409`. |
| `test_drop_waiting_while_a_trade_moves_the_student_to_another_course` | A late drop gets `404` and the traded seat is kept. |
| `test_another_circle_is_used_if_the_first_one_fails` | One student's move becomes impossible at the last moment; the next student in line gets the trade instead. |
| `test_dropping_theory_and_lab_at_once` | Two drops of one unit: one `204`, one `404`, each seat back once. |
| `test_registers_drops_and_trades_mixed` | 40 mixed requests on 10 students: no 500s, right seat counts, no clashes, nobody with half a course. |

**Do these tests really need the lock?** With `lock_trades` replaced by a function that does nothing, both
opposite-request tests failed in 3 of 3 runs: 2 to 6 of the 20 requests got a `500`, because two requests had claimed the same
partner. The data stayed correct even then: `_move` noticed that a student no longer held the unit, raised an error, and
the transaction rolled back.

### 7.9 Cancelling a request

`POST /swap-requests/{id}/cancel` withdraws a pending request.

| Answer | When |
|---|---|
| `200`, status `cancelled` | It was pending, and now it's cancelled. Cancelling again gives the same answer, so a retried cancel is harmless. |
| `409` | Too late: it was already `executed` (the student has moved) or `expired` |
| `404` | No such request |

Cancel takes the trade lock *before* it reads the request, so what it reads can't change before it acts. When cancel took no
lock (tried on purpose in an earlier version), 3 of 5 runs of `test_cancels_racing_the_requests_that_would_match_them`
failed: some swaps answered **500**, and worse, a student was told **"cancelled" while actually being moved**.

**A drop cancels too.** When a student drops a unit, their pending requests to give it up are cancelled
in the same transaction. Those requests could never run anyway.

---

## 8. The tests

Run them with `/run-tests` in Claude Code, or `.venv\Scripts\python.exe -m pytest -v`. There are 243 tests in 10
files. The full run takes a few minutes, mostly the concurrency tests.

### 8.1 `tests/conftest.py`: shared setup

pytest automatically loads `conftest.py`. Its **fixtures** are setup functions that a test requests just by
naming them as a parameter (`def test_x(client, db):`).

**`db` fixture:**
```python
with get_connection() as conn, conn.transaction(force_rollback=True):
    conn.execute("CREATE SCHEMA seatswap_test")
    conn.execute("SET LOCAL search_path TO seatswap_test")
    load_schema(conn)
    yield conn
```
* Opens one connection and starts a transaction with `force_rollback=True`. When the test ends, **everything is
  rolled back**, even if the test passed.
* Creates a fresh **schema** (a named folder of tables inside a database) called `seatswap_test`. `search_path`
  tells PostgreSQL "when I say `students`, I mean `seatswap_test.students`". `SET LOCAL` lasts only for this
  transaction.
* `load_schema` runs `schema.sql` and the timetable, so every test starts with brand-new tables built from the real schema.
* Result: tests **never touch your real data**, and each test starts clean. Even the `CREATE SCHEMA` is undone
  afterwards.

**`client` fixture:**
```python
app.dependency_overrides[get_db] = lambda: db
```
* Tells FastAPI: "for this test, whenever an endpoint asks for `get_db`, give it the test's `db` connection
  instead." So API requests and the test's own checks use **the same connection and transaction**, and the test
  can see what the endpoint wrote.
* `TestClient(app)` sends requests directly into the app in-process. No uvicorn and no real network.
* `finally: del app.dependency_overrides[...]` removes the override even if the test fails, so one test can't
  affect another.

**`course_id` / `student_id` fixtures** insert one row directly with SQL, for tests that need an existing course
or student.

### 8.2 Which bug each test group guards against

| Tests | Bug it would catch |
|---|---|
| `test_create_*` (students, courses, offerings) | Endpoint doesn't save the row, saves wrong values, or doesn't trim whitespace |
| `test_duplicate_*` | Duplicates get saved, or the duplicate *overwrites* the original (e.g. `test_duplicate_offering_is_rejected` checks capacity is still 60) |
| `test_invalid_*_is_not_inserted` (parametrized) | Bad input (missing fields, empty strings, 0 ids, extra fields like `course_id`) gets through |
| `test_unknown_course_is_rejected` | Missing course gives a crash (500) instead of a clear 400 |
| `test_register_takes_a_seat` | Registration saved but `seats_taken` not increased |
| `test_full_offering_is_rejected`, `test_zero_capacity_offering_is_full` | Overbooking |
| `test_second_offering_in_same_course_is_rejected_and_seat_returned` | A seat "leaks": taken in step 1 but never given back after the insert fails |
| `test_unknown_student_is_rejected_and_seat_returned` | Same leak, when the student doesn't exist |
| `test_drop_frees_the_seat` | Drop deletes the row but doesn't free the seat (and checks that someone else can then take it) |
| `test_dropping_twice_frees_only_one_seat` | Repeating a drop frees an extra seat |

`@pytest.mark.parametrize` runs one test function several times with different inputs. That's why
`test_invalid_student_is_not_inserted`, with 4 invalid payloads, shows up as 4 separate tests.

The trade tests are described in section 7.8.

### 8.3 `tests/test_concurrency.py`: many requests at once

The tests above can't test locking. They use one connection, and locks only matter between *different*
connections. Other connections also can't see uncommitted data. So this file works differently:

* The `committed_db` fixture builds a separate `seatswap_concurrency` schema and **commits** its data, so every
  connection can see it. It drops the schema when the test ends.
* `own_connection` replaces `get_db`, so every request opens its **own** connection, as in the real app.
* Each thread makes its own `TestClient`, so requests really run side by side.

**`test_many_students_race_for_limited_seats`**: 50 students register for the same offering at once (1 seat,
then 5 seats). A `Barrier` holds every thread until all 50 are ready, then releases them together. Exactly
`capacity` must get 201 and the rest 409, and `seats_taken` must equal the number of registration rows. Run
against a deliberately broken register (read the count, compare in Python, write the new count), it failed every
time: up to 27 students got into a 5-seat offering.

**`test_simultaneous_drops_of_one_registration`**: 20 requests drop the same registration. A plain race almost
never hits the bad timing, because one drop finishes before the others have even connected. So the test
**forces** it: a separate connection holds the offering's row lock (`FOR UPDATE`), the test waits until
`pg_stat_activity` shows all 20 requests queued behind that lock, and only then releases it. This reproduced
the bug in section 10.

Lesson: a race test that relies on luck can pass while the bug is still there. Holding a lock to force the worst
timing makes the test deterministic.

**`test_waiting_trades_do_not_hold_up_registers`** holds the trade lock, sends 50 trade requests that have to wait for it,
and checks that a student can still register. **`test_more_requests_at_once_than_connections_all_get_an_answer`** sends
120 at once. Both use the app's real connection pool, and both failed or hung before the pool and its waiting lines.

### 8.4 What the tests do **not** prove

* The register race depends on timing, so a pass lowers the risk rather than proving correctness. The CHECK
  constraint is the backup.
* The simultaneous-retries swap test doesn't prove that the idempotency key is looked up *after* the trade lock is taken:
  that timing window is tiny, and an earlier version passed it without locks. Proving it would need the forced-timing trick.
* The mixed test (40 requests at once) checks that the rules hold whatever the order. It doesn't show that every order was
  tried.
* The swap tests that run one request at a time share one transaction, so every request gets the same
  `created_at` (PostgreSQL's `now()` is the transaction's start time). The "oldest first" test is really decided
  by the `id` tie-breaker. In the running app each request is its own transaction, so `created_at` differs.

---

### 8.5 The load test: `loadtest/`

The tests ask "is it correct?". The load test asks "how much can it take, and does the attack we fear really fail?". It
uses **Locust**, a tool that simulates many users, against a real server on a throwaway schema.

| File | What it does |
|---|---|
| `run.py` | Fills the schema, starts the server, runs Locust, then checks the rules and saves the numbers |
| `locustfile.py` | The simulated students: snipers, pairs who trade, and newcomers who register |
| `world.py` | Creates the students and full classes, and checks the rules afterwards |
| `results/` | The numbers quoted in the README |

**The control.** "Snipers got 0 seats" means nothing if the snipers were too weak to get any. So the same snipers also
attack students who trade the WhatsApp way. There they took 79 of the 80 seats after a one-second wait, so the 0 against
SeatSwap means something.

**Before and after.** The same test on the app as it was, and with the pool, the waiting lines and the shorter time under
the lock (one short run each, same laptop):

| Measurement | Before | After |
|---|---|---|
| Trade requests per second, 20 pairs, none pending | 8 | 105 |
| Trade requests per second, 20 pairs, 2,000 pending | 4 | 30 |
| Registrations finished in 10 s, no trades (about 200 sent) | 82 | 180 |
| Registrations finished in 10 s, 60 pairs trading | 9 | 200 |

These are the numbers from the day of the fix, so that both columns were measured the same way. A later rerun, after the
review fixes, gave about 125 trade requests per second with none pending and about 50 with 2,000. Two more runs, with
no other heavy programs running, gave about 225 both times with none pending, and about 80 and then 90 with 2,000. The
last one is the run in `results/` and the README. Nothing in between was meant to make the app faster, and speeds vary
this much between runs on a laptop, so the reruns don't show the code got faster.

**A measuring mistake worth knowing.** The first numbers were wrong because the laptop kept going to sleep during the runs.
`run.py` now keeps it awake, and everything was measured again, the old version included. The rerun hit a similar problem:
another project's browser tests on the same laptop once cut the speed to 4 requests per second. Those speeds were
thrown away. In the last run, the first speed test was slower with 500 requests pending (75 per second) than with 2,000 (95),
which makes no sense, since there is less to search. Windows had started an Office update task at about that moment. That is
the likely cause, not a proven one. The rule that this sign makes a speed test invalid was written down before the run, so
only that test was run again. Close other heavy programs before measuring, and decide what counts as a bad run before you
see the numbers.

---

## 9. Try it yourself

All commands are for PowerShell, run from the project folder (the one that contains `main.py`).

### 9.1 Run the API and click around

```powershell
.venv\Scripts\python.exe -m uvicorn main:app --reload
```
* `--reload` restarts the server whenever you save a code file.
* Open http://127.0.0.1:8000/docs in your browser. This page is generated by FastAPI from your models.
* Try, in order:
  1. `POST /students`: click **Try it out**, send `{"reg_no": "21BCE0001", "name": "Asha"}`. Note the `id`.
  2. `POST /courses`: `{"code": "CS101", "title": "Python"}`.
  3. `POST /offerings`: `{"course_id": <course id>, "faculty_name": "Dr. Rao", "slot_code": "A1", "capacity": 1}`.
  4. `POST /registrations` with the student id and offering id → `201`.
  5. Send step 4 again → `409`. Read the message: which rule caught it?
  6. Send a student with `"name": "   "` → `422`. Which `InputModel` setting caught it?
* Then try a swap. Your offering from step 3 has capacity 1 and is now full.
  1. Create a second student (Ravi) and a second offering of the same course: `"faculty_name": "Dr. Iyer"`,
     same slot, `"capacity": 1`. Register Ravi in it. Both offerings are now full.
  2. `POST /swap-requests` for Asha, from her offering to Ravi's, with `"idempotency_key": "asha-1"` →
     `201`, status `pending`.
  3. `POST /swap-requests` for Ravi, the other way, with `"idempotency_key": "ravi-1"` → `201`, status
     `executed`. `GET /swap-requests/{id}` for Asha's request now says `executed` too.
  4. Send step 2 again, unchanged → `200` and `executed`. Why doesn't this swap Asha back?
  5. Send step 2 with the same key but Ravi's `student_id` → `409`. Why is that better than returning the
     stored request?
* Stop the server with `Ctrl + C`.

Unlike the tests, this writes to the **real** `seatswap` database, and the rows stay there.

### 9.2 Look at the rows in the database

```powershell
& "C:\Program Files\PostgreSQL\17\bin\psql.exe" -U postgres -d seatswap
```
It asks for your PostgreSQL password; type it in yourself. Then try:
```sql
SELECT * FROM students;
SELECT id, faculty_name, capacity, seats_taken FROM offerings;
SELECT * FROM registrations;
\d registrations
```
`\d registrations` lists the table's columns **and its constraints**. Compare them with `schema.sql`. Quit with `\q`.

Try breaking a rule directly in psql, then read PostgreSQL's error message:
```sql
UPDATE offerings SET seats_taken = capacity + 1;
```
That's the CHECK constraint protecting you, with no Python involved at all.

### 9.3 Break-it exercises

Do these on a throwaway Git branch so you can't damage the real code:
```powershell
git switch -c break-it
```
For each exercise: make the change, **write down your prediction** (which tests fail, and with what error),
run the tests, then compare. Undo the change with `git restore main.py ledger.py` before the next one.

**Exercise A.** In `_take_seat` (`ledger.py`), delete ` AND seats_taken < capacity` from the UPDATE.
<details><summary>Answer (predict first!)</summary>

`test_full_offering_is_rejected` and `test_zero_capacity_offering_is_full` fail, and not with a wrong status code:
they fail with a `CheckViolation` error. The Python check is gone, so the UPDATE tries to set `seats_taken` above
`capacity`, and the **database's CHECK constraint refuses it**. Nothing is overbooked, but the user would get a
500 server error instead of a clear 409. Lesson: the database is the last line of defense, and the code's job is
to turn that into a good error message.
</details>

**Exercise B.** In `place` (`ledger.py`), remove the `with conn.transaction():` line and un-indent the code inside it.
<details><summary>Answer</summary>

All the API tests still pass, but 5 tests in `tests/test_ledger.py` fail, such as
`test_place_unit_with_full_lab_takes_nothing`: the theory seat stays taken although the lab was full. The API tests don't
notice because `create_registration` has a savepoint of its own around `place`. Lesson: the ledger promises "all of the
unit or nothing" to *every* caller, so that promise is tested on the ledger itself, not only through one careful caller.
</details>

**Exercise C.** In `create_student`, delete the line `ON CONFLICT (reg_no) DO NOTHING`.
<details><summary>Answer</summary>

`test_duplicate_registration_preserves_original_student` fails with `UniqueViolation`. The UNIQUE rule still
blocks the duplicate, but nothing turns the error into a 409, so the client would get a 500.
</details>

**Exercise D.** In `lock_trades` (`ledger.py`), replace the last two lines of code with `pass`, so it locks nothing.
Then run only these tests: `.venv\Scripts\python.exe -m pytest tests/test_concurrency.py -k opposite`.
<details><summary>Answer</summary>

Both fail, with a few 500s among the 20 responses. Two requests claimed the same partner. The second one's `_move` found
that the partner no longer held the unit, raised an error, and its transaction rolled back. Run it a few times: the count of
500s changes from run to run, because it depends on timing.
</details>

When you're done:
```powershell
git restore main.py ledger.py
git switch main
git branch -D break-it
```

---

## 10. Known gaps (honest list)

Know these. An interviewer will respect you for naming them yourself.

1. **Concurrency is mostly tested.** Registers, drops, trades and cancels are raced against each other (sections 7.8 and
   8.3). Section 8.4 lists the weak spots.

2. **Fixed: two simultaneous drops of the same registration returned 500.** Say an offering had
   `seats_taken = 1` and the same registration was dropped twice at once, with the old drop code:
   * Both requests passed the SELECT in step 1.
   * Request A gave the seat back (count went to 0), deleted the row, and committed.
   * Request B was waiting on the lock. Its UPDATE then computed `0 - 1 = -1`, which broke `CHECK (seats_taken >= 0)`.
   * That `CheckViolation` wasn't caught, so B got **500** instead of 404.

   The data stayed correct (the database blocked it), but the API answered wrongly. It was found by reasoning,
   reproduced by `test_simultaneous_drops_of_one_registration` (19 of 20 requests got 500), then fixed by giving
   the seat back only after the delete succeeds (section 5.5). Found, reproduced, then fixed: that's a good
   interview story.

3. **`swap_requests` trusts the application on some rules.** The schema doesn't check that the student holds the unit they
   give up, or that a lab belongs to the theory class beside it. `POST /swap-requests` checks both, and requests are checked
   again before every search (section 7.5). A raw SQL insert could still break them.

4. **Few GET endpoints.** Only swap requests can be read through the API (`GET /swap-requests/{id}`).
   Everything else is visible only through psql or the tests.

5. **Fixed: no cancel, and drop left pending requests behind.** A student couldn't withdraw a pending request,
   and after a drop the old request sat as `pending` until a later swap search marked it `expired`. Both are
   handled now (section 7.9). Anyone who knows a request's id can cancel it, because the system has no logins
   by design.

6. **Fixed: slot clashes weren't detected.** Registers and swaps that would give a student two classes at the same
   time are now refused (section 6.5).

7. **Trades run one at a time.** One lock for the whole system is simple to prove correct, but it limits trade requests to
   about 225 per second, and to about 90 with 2,000 pending, because each search still loads every pending request
   (section 8.5). The limits also assume one server process: several would share PostgreSQL's 100 connections.

8. **A lab course must be created before anyone registers for its theory.** Otherwise those students would hold half a course
   and couldn't add the lab. `POST /courses` refuses it (`409`) if anyone holds or has asked for a class of the theory. It
   locks the theory course's row first (`FOR UPDATE`), and every register or trade request takes a shared lock
   (`FOR KEY SHARE`) on the course it wants, so neither can slip past the other's check. Students never wait for each other
   on this lock.

---

## 11. Glossary and interview questions

### Glossary

| Term | Meaning |
|---|---|
| Endpoint | One URL + method (e.g. `POST /registrations`) and the function that handles it |
| Status code | Number summarizing the result: 201 created, 204 done/no body, 400 bad reference, 404 not found, 409 conflicts with current state, 422 invalid input, 500 server crashed |
| Constraint | A rule the database enforces on every change (`UNIQUE`, `CHECK`, `FOREIGN KEY`, `NOT NULL`) |
| Foreign key | "This column must match an existing row in that table" |
| Transaction | All-or-nothing group of statements (`COMMIT` / `ROLLBACK`) |
| Savepoint | A bookmark inside a transaction you can roll back to |
| Atomic | Happens completely or not at all; nobody sees it half done |
| Race condition | A bug that depends on the timing of two things running at once |
| Row lock | A claim on a row that makes other writers wait until your transaction ends |
| Deadlock | Two transactions each waiting for a lock the other holds |
| Idempotent | Doing it twice has the same effect as doing it once |
| Dependency injection | The framework hands your function what it needs (e.g. a connection) instead of the function creating it |
| Fixture | pytest setup code a test requests by naming it as a parameter |
| SQL injection | An attack where input is run as SQL; prevented by `%s` placeholders |
| Idempotency key | A unique value the client sends with a request, so a retry can be recognized and answered with the original result |
| Partial unique index | A UNIQUE rule that only counts rows matching a `WHERE`, such as "only pending requests" |
| `SELECT ... FOR UPDATE` | Reads a row and takes the same lock an UPDATE would, without changing anything |
| Stale request | A pending request that can no longer run, for example because the student left the unit they offered |
| Unit | The offerings a student takes, drops or trades as one thing: `(theory, lab)` or `(offering,)` |
| Circle (cycle) | Requests where each student's wanted unit is the one the next student gives up, back to the first |
| Advisory lock | A PostgreSQL lock on a number the application chooses, not on a row |
| Shared / exclusive lock | Several may hold it together / only one may hold it, with nobody sharing |

### Questions you should be able to answer

Try answering out loud before reading the model answer.

1. **Why put rules like "no overbooking" in the database instead of only in Python?**
   Many requests run at once and code can have bugs. The database checks every change atomically, no matter which
   code path made it. It's the last line of defense.

2. **How do you stop two people from taking the last seat?**
   One conditional UPDATE (`... WHERE seats_taken < capacity`) both checks and takes the seat. The row lock makes
   the second request wait, and PostgreSQL re-checks the condition after the wait, so the second one gets 0 rows → 409.
   The CHECK constraint is the backup.

3. **Why `ON CONFLICT DO NOTHING` instead of checking first with SELECT?**
   Check-then-insert is a race: both requests can pass the check. `ON CONFLICT` makes the database decide in one
   atomic step.

4. **What's a savepoint and why is one used in register?**
   A bookmark inside a transaction. Taking the seat and inserting the registration must succeed or fail together.
   If the insert fails, rolling back to the savepoint gives the seat back and leaves the connection usable.

5. **What is a deadlock and how does the code avoid it?**
   Two transactions each waiting on the other's lock. We always take the trade lock, then offerings, then students, then
   registrations, and lock several rows of a kind lowest id first. One consistent order can't form a cycle.

6. **How do your tests avoid touching real data?**
   Each test runs inside a transaction that is always rolled back, in a separate `seatswap_test` schema built
   fresh from `schema.sql`. The API uses the same connection through FastAPI's dependency override.

7. **What do your tests not cover?**
   The lock-before-lookup order for retries, and every possible order of a race (section 8.4). Then explain how the
   concurrency tests work: one connection per request on committed data, and a held lock to force the worst
   timing (section 8.3).

8. **How do you keep the database password out of the code?**
   It lives in `.env`, which is git-ignored. `python-dotenv` loads it into environment variables, which psycopg
   reads automatically.

9. **Tell me about a bug you found.**
   Two simultaneous drops of the same registration returned 500 (section 10, gap #2). I found it by reasoning,
   wrote a test that forced the bad timing by holding a row lock, watched 19 of 20 requests fail, then fixed it
   by giving the seat back only after the delete succeeded.

10. **How does a swap stop a third student from taking a seat?**
    The swap never frees a seat. It moves everyone in one transaction and never changes `seats_taken`,
    so there is no moment when either offering has room. It also works when both offerings are full, which
    drop-then-register never could.

11. **Two opposite swap requests arrive at the same moment. How do you make sure they match?**
    Both take the one trade lock first, so they run one after the other. The second one then
    sees the first one's committed request and matches it. Searching before locking would let both find
    nothing and stay pending forever, with no error to show it.

12. **What happens if a client retries a swap request?**
    The idempotency key is looked up first. The same request gets the stored one back (`200`), even if the swap
    has executed since. The same key with a different request gets `409`, because returning the stored request
    would silently tell the client a request it never made was saved.

13. **You check "does the partner still hold the unit?" and then act on it. Isn't that a race?**
    Only if the state can change in between. The trade lock is held from the check to the act, so no drop, cancel or
    other trade can run in the middle. A register can, but it only adds classes, and the database refuses a move that
    would clash with one. `_move` also checks that it found every registration it expected: if the locking ever broke,
    the trade would fail and roll back instead of half-running.

14. **How do you stop a student from having two classes at once, even if both requests arrive together?**
    An exclusion constraint on the class times refuses overlapping rows for one student. Checking in Python isn't
    enough: the two requests touch different courses, so neither sees the other's uncommitted registration.

15. **If the constraint guarantees it, why also lock the student's row?**
    The constraint keeps the data right, but two simultaneous inserts can deadlock on it, and one gets a 500. The
    lock makes them take turns, so the loser gets a clear 409.

16. **Why one lock for all trades instead of locking only the courses involved?**
    A circle can pass through any course, and which ones is known only after the search. With narrower locks, two halves of
    one circle could search at the same time and both find nothing. One lock is easy to prove correct. The price is that
    trades run one at a time: about 225 requests a second, or 90 with 2,000 pending. Registering doesn't take the lock.

17. **Why isn't a plain breadth-first search enough to find a circle?**
    It remembers one way to reach each unit. If that way uses a student who is needed again later, it misses a circle that
    exists. So the code tries each length in turn and walks the paths, skipping students already in them.

18. **Why does a trade into another course give the registration a new id?**
    A drop names a registration id. If the id moved with the student, a drop sent for the old course and delayed in the
    network would delete the class they had just traded for. With a new id it gets a 404.

19. **What did load testing find that your tests didn't?**
    Every request opened its own connection, so a crowd went past PostgreSQL's limit and got 500s. Registers don't take the
    trade lock, but trades waiting for it used up the threads they share. A connection pool with waiting lines fixed both.

20. **How do you know the sniper test is fair?**
    It has a control. The same snipers attack students who drop and re-register by hand, and take every seat after a
    one-second wait. Against SeatSwap they take none.

---

## 12. Decisions log

Each entry records a design choice, the alternatives considered, and **why** it was chosen. From Week 2 on, you
make the choice and write the reason in your own words.

| # | Decision | Alternatives | Why | Decided by |
|---|---|---|---|---|
| 1 | Raw SQL with psycopg, no ORM | SQLAlchemy ORM | Locking and transaction behavior are visible in the code, which is the point of the project | Claude (Week 1) |
| 2 | `seats_taken` counter column on offerings | Count registrations every time | One row to check, change, and lock atomically | Claude (Week 1) |
| 3 | Duplicates via `ON CONFLICT DO NOTHING` | SELECT-then-INSERT | No race; the database decides | Claude (Week 1) |
| 4 | Server derives `course_id` from the offering | Client sends it | A client can't lie about which course an offering belongs to | Claude (Week 1) |
| 5 | Tests in a rolled-back transaction in a throwaway schema | Separate test database, delete rows after each test | Fast, never touches real data, nothing to clean up | Claude (Week 1) |
| 6 | | | | You (Week 2) |
| 7 | Theory and lab are separate offerings that move together | One combined offering, plus separate repeater offerings | Real seat counts, and a class can split into two lab groups | You (2026-12-23) |
| 8 | One trade lock for the whole system | Lock only the courses in the circle; a background matcher | Simple to prove, and two requests can't miss each other. Costs trades per second | You (2026-12-23) |
| 9 | A repeater trades only with a repeater of the same part | Let anyone take the seat | Otherwise a lab seat would be left free | You (2026-12-23) |
| 10 | A trade into another course makes a new registration id | Keep the id | A late drop can't delete the class just traded for | Claude, approved by you (2026-12-23) |
| 11 | Connection pool of 30, with a waiting line in front and a separate one of 4 for trades | A new connection per request; a pool alone | The load test showed 500s and slow registers; a pool alone can use up every thread | Claude, approved by you (2026-12-25) |
| 12 | Search first, then check only the circle found | Check every pending request before each search | Less time under the one lock. A stale request may show `pending` for longer | Claude (2026-12-25) |
| 13 | Trade logic in its own file, `trading.py`, with no HTTP in it | Leave it in `main.py` | Each file has one job, and another system could use the trades without our API. Behaviour is unchanged | Claude, approved by you (2026-12-25) |
