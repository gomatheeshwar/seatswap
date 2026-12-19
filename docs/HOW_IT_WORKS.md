# How SeatSwap Works

This guide explains the SeatSwap code as it stands at the end of Week 1, plus the first Week 2 work: concurrency
tests and the drop fix they led to. Read it with the code open beside it.
Line references like `main.py:193` point to the exact place being described.

**How to use this guide:** read one section, then go and look at the code it describes. If any sentence doesn't
make sense, write your question down: that's the part we'll go over together. Section 8 has things to try
yourself, and section 10 lists the questions you should be able to answer in an interview.

## Contents

1. [The problem and the big picture](#1-the-problem-and-the-big-picture)
2. [How the stack connects](#2-how-the-stack-connects)
3. [The database: `schema.sql`](#3-the-database-schemasql)
4. [Connecting to the database: `db.py`](#4-connecting-to-the-database-dbpy)
5. [The API: `main.py`](#5-the-api-mainpy)
6. [Transactions, savepoints, and locks](#6-transactions-savepoints-and-locks)
7. [The tests](#7-the-tests)
8. [Try it yourself](#8-try-it-yourself)
9. [Known gaps (honest list)](#9-known-gaps-honest-list)
10. [Glossary and interview questions](#10-glossary-and-interview-questions)
11. [Decisions log](#11-decisions-log)

---

## 1. The problem and the big picture

In VIT's FFCS, swapping faculties with a friend takes two separate steps: you drop your seat, then register for
the other one. Between those steps your old seat is free, and a third student can take it. Then the swap fails
and one of you has no seat.

SeatSwap's goal is to make the swap **atomic**: the whole exchange happens, or none of it does, and no outsider can
take a seat in the middle. Week 1 built the foundation: students, courses, offerings (sections), and
register/drop done safely. Swaps come in Week 2.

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
2. `load_dotenv()` (`db.py:6`) copies each line of `.env` into the process's **environment variables**: named
   values any program can read.
3. `psycopg.connect()` (`db.py:11`) is called with no host, user, or password. That works because PostgreSQL's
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
    }
    offerings {
        bigint id PK
        bigint course_id FK
        text faculty_name
        text slot_code
        int capacity
        int seats_taken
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
        bigint to_offering_id FK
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

**`swap_requests`**: not used yet (Week 2). Each row means "I hold `from_offering`, I want `to_offering`".
* `idempotency_key TEXT NOT NULL UNIQUE`: the client attaches a unique key to each request. If the network fails
  and the client sends the same request again, the second insert breaks the UNIQUE rule, so the request can't be
  applied twice. *Bug prevented:* double execution on retry.
* `CHECK (from_offering_id <> to_offering_id)`: you can't ask to swap a section for itself.

**Indexes** (the last two lines) work like a book's index: they let PostgreSQL find rows without scanning the
whole table.
* `idx_swap_pending` speeds up "find pending requests from offering X to offering Y", which swap matching will
  need constantly.
* `idx_registrations_offering` speeds up "who is in offering X?".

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
```

A **model** describes what a JSON body must look like. FastAPI uses it to check every incoming request
**before** your function runs. If the check fails, FastAPI replies `422 Unprocessable Entity` and your function
never runs.

`InputModel` is the shared base, so every input model gets three rules:
* `str_strip_whitespace=True`: `"  Dr. Rao "` becomes `"Dr. Rao"`. Without it, `"A1"` and `"A1 "` would count
  as different slots.
* `str_min_length=1`: empty strings (including `"   "` once trimmed) are rejected.
* `extra="forbid"`: unknown fields are rejected. This matters: `RegistrationCreate` has no `course_id`, so a
  client **can't** send its own `course_id`. The server works out the course from the offering. If a client could
  send one, it could lie about it.

`Field(gt=0)` means "greater than 0" and `Field(ge=0)` means "greater than or equal to 0". IDs start at 1, so 0 or
negative IDs are rejected straight away.

Each `XCreate` model is the **input**, and the model `X` that inherits from it adds `id` and other
server-decided fields for the **output**. Writing `def create_student(...) -> Student` tells FastAPI to shape and
check the response using `Student`.

### 5.2 The database dependency: `DbConn`

```python
def get_db():
    with get_connection() as conn:
        yield conn

DbConn = Annotated[psycopg.Connection, Depends(get_db, scope="function")]
```

This is **dependency injection**. When an endpoint has the parameter `conn: DbConn`, FastAPI calls `get_db()`
for you and passes in the connection. The endpoint never opens or closes connections itself.

Because `get_db` uses `yield`, it runs in two halves:

1. **Before the endpoint:** open a connection and hand it over (`yield conn`).
2. **After the endpoint:** the `with` block ends. A psycopg connection's `with` block does one of two things:
   * **commits** (makes the changes permanent) if no error happened, or
   * **rolls back** (undoes everything) if an error happened, including the `HTTPException` our code raises for
     409/400/404.

   Then it closes the connection.

`scope="function"` means step 2 happens **before the response is sent**, not after. So the client only gets
`201 Created` once the data is actually committed. If the commit failed, the client would see an error instead
of a false "success".

So: **one request = one connection = one transaction.** A request either fully happens or fully doesn't.

### 5.3 Endpoints for creating things: "let the database decide"

`POST /students` (`main.py:81`), `POST /courses` (`main.py:111`), and `POST /offerings` (`main.py:145`) all follow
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

`POST /offerings` also has to handle a `course_id` that doesn't exist. The foreign key makes PostgreSQL raise
`ForeignKeyViolation`. We catch it and answer `400 Bad Request`. The INSERT is wrapped in `with conn.transaction():`
so the failed statement is cleanly undone (section 6.2 explains why).

`raise HTTPException(...) from None`: `from None` hides the original database error from the error printout.
It's tidiness only.

### 5.4 `POST /registrations`: register (`main.py:193`)

Step by step:

1. **Take a seat, but only if one is free**, in a single statement:
   ```sql
   UPDATE offerings SET seats_taken = seats_taken + 1
   WHERE id = %s AND seats_taken < capacity
   RETURNING course_id
   ```
   If the offering is full (or doesn't exist), no row matches and nothing changes. `RETURNING course_id`
   also gives us the offering's course, so the client never has to send it.
2. **No row came back?** Check whether the offering exists at all. If not: `400 Offering does not exist`.
   If it does: `409 Offering is full`.
3. **Insert the registration** with the course from step 1.
4. **The insert fails?**
   * `UniqueViolation`: the student already holds an offering in this course → `409`.
   * `ForeignKeyViolation`: the offering exists (step 1 proved it), so the student must not → `400`.

   Either way the seat taken in step 1 must be given back. That's the job of `with conn.transaction():`,
   which wraps steps 1–3. An error inside the block undoes **both** the seat change and the insert. They succeed
   or fail together.

```mermaid
sequenceDiagram
    participant C as Client
    participant F as FastAPI
    participant E as create_registration
    participant P as PostgreSQL
    C->>F: POST /registrations {"student_id": 1, "offering_id": 7}
    F->>F: Validate JSON with RegistrationCreate (else 422)
    F->>E: call with conn (from get_db)
    E->>P: BEGIN (transaction block starts)
    E->>P: UPDATE offerings ... WHERE id=7 AND seats_taken < capacity
    P-->>E: course_id (and row 7 is now LOCKED)
    E->>P: INSERT INTO registrations ...
    P-->>E: new id
    E->>P: COMMIT (block ends, lock released)
    E-->>F: Registration(...)
    F->>F: get_db cleanup (with-block exit)
    F-->>C: 201 Created + JSON
```

### 5.5 `DELETE /registrations/{id}`: drop (`main.py:258`)

1. Look up the registration's `offering_id`. If it's missing: `404`.
2. Inside a transaction block:
   * **Lock the offering first**: `SELECT 1 FROM offerings WHERE id = %s FOR UPDATE`. `FOR UPDATE` takes the
     same row lock an UPDATE would, without changing anything. The result is never used: the lock is the point.
   * Delete the registration.
   * If the delete finds nothing, another request dropped it while we waited for the lock: `404`.
   * Only now, knowing this request really removed the registration, give the seat back:
     `UPDATE offerings SET seats_taken = seats_taken - 1`.

Why the offering first? Register also touches the offering first, then the registration. Keeping the same
order everywhere prevents deadlocks (section 6.4).

Why give the seat back last? An earlier version gave it back *before* the delete, and undid that if the delete
found nothing. When two drops of the same registration raced for the offering's last seat, the second one
computed `0 - 1`, the CHECK constraint refused it, and the client got a 500. Section 9 has the full story.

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
* In `create_registration`, the block is the first thing the request does, so it's a real `BEGIN ... COMMIT`.
* In `drop_registration`, the SELECT runs first and has already started a transaction, so the block is a savepoint.
* In the **tests**, every request runs inside the test's own outer transaction (section 7), so these blocks are
  always savepoints. That's why the test can keep querying after a failed request.

**Why use the block at all, if the whole request rolls back on error anyway?** Honestly, in the running app the
request-level rollback (section 5.2) would also give the seat back. The block makes "these statements succeed or
fail together" a property **of the function itself**, so it stays correct even when the caller catches the error
and keeps using the connection. The tests do exactly that, and swap execution will too.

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

The standard cure is to **always lock rows in the same order**. Register and drop both lock the **offering** row
first, then touch the **registration** row. Two requests can wait on each other, but never in a circle.

A concrete case: suppose drop deleted the registration *before* locking the offering. A student dropping and
re-registering for the same offering at the same moment could then deadlock:

| | Drop | Register |
|---|---|---|
| 1 | `DELETE` registration → locks the registration row | |
| 2 | | `UPDATE offerings` → locks the offering |
| 3 | | `INSERT` registration → same student and course, so the UNIQUE check waits for the drop |
| 4 | `UPDATE offerings` → waits for the register | |

That's why drop starts with `SELECT ... FOR UPDATE` on the offering, even though it never uses the result.

This becomes essential in Week 2. A swap touches **two** offerings, and two swaps between the same pair could lock
them in opposite orders. The usual fix is to lock in a fixed order, for example ascending `id`.

---

## 7. The tests

Run them with `/run-tests` in Claude Code, or `.venv\Scripts\python.exe -m pytest -v`. There are 34 tests in 5 files.

### 7.1 `tests/conftest.py`: shared setup

pytest automatically loads `conftest.py`. Its **fixtures** are setup functions that a test requests just by
naming them as a parameter (`def test_x(client, db):`).

**`db` fixture:**
```python
with get_connection() as conn, conn.transaction(force_rollback=True):
    conn.execute("CREATE SCHEMA seatswap_test")
    conn.execute("SET LOCAL search_path TO seatswap_test")
    conn.execute(schema.read_text(encoding="utf-8"))
    yield conn
```
* Opens one connection and starts a transaction with `force_rollback=True`. When the test ends, **everything is
  rolled back**, even if the test passed.
* Creates a fresh **schema** (a named folder of tables inside a database) called `seatswap_test`. `search_path`
  tells PostgreSQL "when I say `students`, I mean `seatswap_test.students`". `SET LOCAL` lasts only for this
  transaction.
* Runs `schema.sql`, so every test starts with brand-new, empty tables built from the real schema.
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

### 7.2 Which bug each test group guards against

| Tests | Bug it would catch |
|---|---|
| `test_create_*` (students, courses, offerings) | Endpoint doesn't save the row, saves wrong values, or doesn't trim whitespace |
| `test_duplicate_*` | Duplicates get saved, or the duplicate *overwrites* the original (e.g. `test_duplicate_offering_is_rejected` checks capacity is still 60) |
| `test_invalid_*_is_not_inserted` (parametrized) | Bad input (missing fields, empty strings, 0 ids, extra fields like `course_id`) gets through |
| `test_unknown_course_is_rejected` | Missing course gives a crash (500) instead of a clear 400 |
| `test_register_takes_a_seat` | Registration saved but `seats_taken` not increased |
| `test_full_offering_is_rejected`, `test_zero_capacity_offering_is_full` | Overbooking |
| `test_second_offering_in_same_course_is_rejected_and_seat_returned` | A seat "leaks": taken in step 1 but never given back after the insert fails |
| `test_unknown_student_is_rejected_and_seat_returned` | Same leak, through the foreign-key path |
| `test_drop_frees_the_seat` | Drop deletes the row but doesn't free the seat (and checks that someone else can then take it) |
| `test_dropping_twice_frees_only_one_seat` | Repeating a drop frees an extra seat |

`@pytest.mark.parametrize` runs one test function several times with different inputs. That's why
`test_invalid_student_is_not_inserted`, with 4 invalid payloads, shows up as 4 separate tests.

### 7.3 `tests/test_concurrency.py`: many requests at once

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
the bug in section 9.

Lesson: a race test that relies on luck can pass while the bug is still there. Holding a lock to force the worst
timing makes the test deterministic.

### 7.4 What the tests do **not** prove

* The register race depends on timing, so a pass lowers the risk rather than proving correctness. The CHECK
  constraint is the backup.
* No test yet races a register against a drop, and swaps don't exist yet.

---

## 8. Try it yourself

All commands are for PowerShell, run from the project folder (the one that contains `main.py`).

### 8.1 Run the API and click around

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
* Stop the server with `Ctrl + C`.

Unlike the tests, this writes to the **real** `seatswap` database, and the rows stay there.

### 8.2 Look at the rows in the database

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

### 8.3 Break-it exercises

Do these on a throwaway Git branch so you can't damage the real code:
```powershell
git switch -c break-it
```
For each exercise: make the change, **write down your prediction** (which tests fail, and with what error),
run the tests, then compare. Undo the change with `git restore main.py` before the next one.

**Exercise A.** In `create_registration`, delete ` AND seats_taken < capacity` from the UPDATE.
<details><summary>Answer (predict first!)</summary>

`test_full_offering_is_rejected` and `test_zero_capacity_offering_is_full` fail, and not with a wrong status code:
they fail with a `CheckViolation` error. The Python check is gone, so the UPDATE tries to set `seats_taken` above
`capacity`, and the **database's CHECK constraint refuses it**. Nothing is overbooked, but the user would get a
500 server error instead of a clear 409. Lesson: the database is the last line of defense, and the code's job is
to turn that into a good error message.
</details>

**Exercise B.** In `create_registration`, remove the `with conn.transaction():` line and un-indent the code inside it.
<details><summary>Answer</summary>

`test_second_offering_in_same_course_is_rejected_and_seat_returned` and
`test_unknown_student_is_rejected_and_seat_returned` fail with `InFailedSqlTransaction`. With no savepoint, the
failed INSERT leaves the whole test transaction **aborted**: PostgreSQL refuses every later statement until a
rollback. So the test's next query (`seats_taken(...)`) can't run. This is exactly the "caller keeps using the
connection" case from section 6.2.
</details>

**Exercise C.** In `create_student`, delete the line `ON CONFLICT (reg_no) DO NOTHING`.
<details><summary>Answer</summary>

`test_duplicate_registration_preserves_original_student` fails with `UniqueViolation`. The UNIQUE rule still
blocks the duplicate, but nothing turns the error into a 409, so the client would get a 500.
</details>

When you're done:
```powershell
git restore main.py
git switch main
git branch -D break-it
```

---

## 9. Known gaps (honest list)

Know these. An interviewer will respect you for naming them yourself.

1. **Concurrency is only partly tested.** Register-vs-register and drop-vs-drop are tested (section 7.3).
   Register-vs-drop and swaps are not yet.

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

3. **`swap_requests` trusts the application on two rules.** The schema doesn't force `from_offering` and
   `to_offering` to be in the same course, and it doesn't check that the student actually holds `from_offering`.
   Both must be checked when a swap is executed, because a student may have dropped the course since asking.

4. **No GET endpoints.** You can't read data through the API yet, only through psql or the tests.

5. **FFCS slot clashes aren't modeled.** Two courses in the same time slot aren't detected. This is deliberately
   out of scope.

---

## 10. Glossary and interview questions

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
   Two transactions each waiting on the other's lock. We always lock the offering before the registration, so
   locks are taken in one consistent order and can't form a cycle.

6. **How do your tests avoid touching real data?**
   Each test runs inside a transaction that is always rolled back, in a separate `seatswap_test` schema built
   fresh from `schema.sql`. The API uses the same connection through FastAPI's dependency override.

7. **What do your tests not cover?**
   A register racing a drop, and swaps. Then explain how the concurrency tests work: one connection per request
   on committed data, and a held lock to force the worst timing (section 7.3).

8. **How do you keep the database password out of the code?**
   It lives in `.env`, which is git-ignored. `python-dotenv` loads it into environment variables, which psycopg
   reads automatically.

9. **Tell me about a bug you found.**
   Two simultaneous drops of the same registration returned 500 (section 9, gap #2). I found it by reasoning,
   wrote a test that forced the bad timing by holding a row lock, watched 19 of 20 requests fail, then fixed it
   by giving the seat back only after the delete succeeded.

---

## 11. Decisions log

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
