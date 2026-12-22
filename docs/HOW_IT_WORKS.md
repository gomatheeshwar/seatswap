# How SeatSwap Works

This guide explains the SeatSwap code as it stands at the end of Week 2: register and drop, concurrency tests,
and atomic two-way swaps. Read it with the code open beside it.
Line references like `main.py:212` point to the exact place being described.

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
7. [Two-way swaps](#7-two-way-swaps)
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
take a seat in the middle. Week 1 built the foundation: students, courses, offerings (sections), and
register/drop done safely. Week 2 added concurrency tests and atomic two-way swaps (section 7). Multi-party swaps
come in Week 3.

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

**`swap_requests`**: used by the swap endpoints (section 7). Each row means "I hold `from_offering`, I want
`to_offering`".
* `idempotency_key TEXT NOT NULL UNIQUE`: the client attaches a unique key to each request. If the network fails
  and the client sends the same request again, the second insert breaks the UNIQUE rule, so the request can't be
  applied twice. *Bug prevented:* double execution on retry.
* `CHECK (from_offering_id <> to_offering_id)`: you can't ask to swap a section for itself.

**Indexes** (the last lines of the file) work like a book's index: they let PostgreSQL find rows without
scanning the whole table.
* `idx_swap_pending` speeds up "find pending requests from offering X to offering Y", which swap matching does
  on every request.
* `idx_registrations_offering` speeds up "who is in offering X?".
* `uq_swap_one_pending` is a *unique* index, so it's also a rule: one pending swap request per student per
  offering given up. Section 7.5 explains it.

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

`POST /students` (`main.py:100`), `POST /courses` (`main.py:130`), and `POST /offerings` (`main.py:164`) all follow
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

### 5.4 `POST /registrations`: register (`main.py:235`, `ledger.py:68`)

The route itself is two lines: it calls `ledger.place` and turns the result into a `Registration`. All the work
is in **the registration ledger** (`ledger.py`), the only code that creates, moves or deletes registrations or
changes `seats_taken`. The ledger knows nothing about HTTP: when it refuses (offering full, student unknown...)
it raises its own error, such as `ledger.OfferingFull("Offering is full")`, and one exception handler in
`main.py` (`main.py:25`) turns each kind into its status code with the message as `detail`. By the time that
handler runs, FastAPI has already passed the error through `get_db`, so the request's transaction is rolled back.

Step by step, inside `place`:

1. **Take a seat, but only if one is free**, in a single statement:
   ```sql
   UPDATE offerings SET seats_taken = seats_taken + 1
   WHERE id = %s AND seats_taken < capacity
   RETURNING course_id
   ```
   If the offering is full (or doesn't exist), no row matches and nothing changes. `RETURNING course_id`
   also gives us the offering's course, so the client never has to send it.
2. **No row came back?** Check whether the offering exists at all. If not: `UnknownOffering` → `400 Offering
   does not exist`. If it does: `OfferingFull` → `409 Offering is full`.
3. **Insert the registration** with the course from step 1.
4. **The insert fails?**
   * `UniqueViolation`: the student already holds an offering in this course → `AlreadyInCourse` → `409`.
   * `ExclusionViolation`: the offering's class times overlap a class the student already has → `Clash` →
     `409` (section 6.5).

   An unknown student is caught just before the insert, when `place` locks the student's row and finds none:
   `UnknownStudent` → `400`.

   In every case the seat taken in step 1 must be given back. That's the job of `with conn.transaction():`,
   which wraps steps 1–3. An error inside the block undoes **both** the seat change and the insert. They succeed
   or fail together.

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
    E->>L: place(conn, 1, 7)
    L->>P: SAVEPOINT (with conn.transaction())
    L->>P: UPDATE offerings ... WHERE id=7 AND seats_taken < capacity
    P-->>L: course_id (and row 7 is now LOCKED)
    L->>P: INSERT INTO registrations ...
    P-->>L: new id
    L->>P: RELEASE SAVEPOINT
    L-->>E: Placement(registration_id, course_id)
    E-->>F: Registration(...)
    F->>P: COMMIT (get_db cleanup, lock released)
    F-->>C: 201 Created + JSON
```

### 5.5 `DELETE /registrations/{id}`: drop (`main.py:252`, `ledger.py:112`)

The route calls `ledger.remove`, then cancels the student's pending swap requests from the offering they left,
in the same transaction. The cancelling stays in the route on purpose: the ledger knows nothing about swap
requests, so any booking system could use it.

Inside `remove`:

1. Look up the registration's `offering_id`. If it's missing: `RegistrationNotFound` → `404`.
2. **Lock the whole course first**: `lock_course` takes `SELECT ... FOR UPDATE` on every offering of the
   course, lowest id first, the same locks swap requests and cancels take. `FOR UPDATE` takes the same row lock
   an UPDATE would, without changing anything. The result is never used: the lock is the point.
3. `DELETE ... RETURNING student_id, offering_id`. If the delete finds nothing, another request dropped it while
   we waited for the locks: `404`.
4. Give the seat back to the offering the delete returned: `UPDATE offerings SET seats_taken = seats_taken - 1`.
   Steps 3 and 4 run in a savepoint, so they succeed or fail together.

Why lock the **course**, when the registration is in one offering? Because the read in step 1 took no lock: a
swap may move the registration to another offering before we get the locks. But a swap never leaves the course
(the course of a registration never changes), so locking every offering of the course covers wherever the
registration is now, and once we hold the locks no swap can move it. The delete then returns the offering it
was *really* in, and the seat goes back there. An earlier version locked only the offering it read in step 1, and
needed a retry loop for the case where a swap had moved the registration meanwhile. The course lock removed the
loop. Its cost: while a drop runs, registrations into other offerings of the same course wait a moment.

The locks last until the transaction ends, so the route's request cancelling, which runs after `remove`, is
covered too: no swap can be using those requests while they are cancelled.

Why lock before touching the registration? Register also touches the offering first, then the registration.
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
* In `create_registration`, the block is the first thing the request does, so it's a real `BEGIN ... COMMIT`.
* In `drop_registration`, the SELECT runs first and has already started a transaction, so the block is a savepoint.
* In the **tests**, every request runs inside the test's own outer transaction (section 8), so these blocks are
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

The standard cure is to **always lock rows in the same order**. Offerings are always locked before
registrations, and several offerings always in ascending `id` order:

* Register locks the one **offering** it takes a seat in, then the **student** (section 6.5), then inserts the
  **registration**.
* A swap locks the course's offerings, then **every student it moves**, lowest `id` first. So everyone takes
  offerings before students, and students in one order.
* Drop, swap requests and cancels lock **every offering of the course**, lowest `id` first (`lock_course`), then
  touch registrations or swap requests.

Two requests can wait on each other, but never in a circle.

A concrete case: suppose drop deleted the registration *before* locking the offering. A student dropping and
re-registering for the same offering at the same moment could then deadlock:

| | Drop | Register |
|---|---|---|
| 1 | `DELETE` registration → locks the registration row | |
| 2 | | `UPDATE offerings` → locks the offering |
| 3 | | `INSERT` registration → same student and course, so the UNIQUE check waits for the drop |
| 4 | `UPDATE offerings` → waits for the register | |

That's why drop starts with `SELECT ... FOR UPDATE` on the course's offerings, even though it never uses the
result.

This matters even more for swaps (section 7). A swap touches several offerings, and two swaps between the same
pair (X→Y and Y→X) would lock them in opposite orders if each locked its own `from` first. So every swap locks
all the course's offerings in ascending `id` order, whichever direction it goes.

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

1. **When the request is made.** If `to_offering` overlaps one of the student's *other* courses → `409`. The offering
   they are giving up doesn't count.
2. **When looking for a cycle.** `usable_requests` expires pending requests that clash with something the student
   registered for since asking, so the search never builds a cycle on them.
3. **When moving.** A student can still register a clashing course between points 2 and 3, because that course has
   its own locks. Then the constraint refuses the move, `rotate` undoes the whole cycle, and the new request is saved
   as `pending`.

**How it is tested.** One student registers for 10 clashing courses at once: exactly one succeeds. With the
constraint removed on purpose, all 10 succeed, so the test does catch the bug. Another test races 10 swaps against
10 registrations that clash with them: each student ends up with one or the other, never both.

---

## 7. Two-way swaps

Asha holds offering X and wants Y. Ravi holds Y and wants X. This section explains how SeatSwap swaps them
atomically. The code is `create_swap_request` (`main.py:362`) and `execute_matching_swap` (`main.py:448`).

### 7.1 The key idea: a swap never frees a seat

The whole swap is two updates:

```sql
UPDATE registrations SET offering_id = Y WHERE student_id = Asha AND offering_id = X;
UPDATE registrations SET offering_id = X WHERE student_id = Ravi AND offering_id = Y;
```

`seats_taken` never changes: X loses Asha and gains Ravi, and Y loses Ravi and gains Asha. That gives two
properties:
* **No seat is ever free**, not even for a moment, so there is no window for a third student. That's the FFCS
  problem this project exists to solve.
* **Full offerings can swap**, which is the normal case in FFCS.

Compare it with "drop X, then register Y", which is how FFCS works today. The drop frees a seat that anyone can
take. And if both offerings are full, the register fails because Y is still full, so the swap can never work
that way at all.

### 7.2 The API

```text
POST /swap-requests   {"student_id", "from_offering_id", "to_offering_id", "idempotency_key"}
GET  /swap-requests/{id}
POST /swap-requests/{id}/cancel
```

A swap request means "I hold `from`, I want `to`". `POST` answers with the request, including its `status`:

| Answer | When |
|---|---|
| `201`, status `pending` | Saved; nobody is waiting to go the other way yet |
| `201`, status `executed` | Saved and swapped straight away with a waiting opposite request |
| `200` | A retry: this idempotency key was already used for the same request, so the stored one comes back |
| `409` | The student doesn't hold `from`, already has a pending request from it, or the key was used for a *different* request |
| `400` | `to` doesn't exist or is in a different course |
| `422` | Invalid input, including `from == to` and any attempt to set `status` |

A request moves through these statuses:

```mermaid
stateDiagram-v2
    [*] --> pending: POST, no match yet
    [*] --> executed: POST, matched at once
    pending --> executed: an opposite request arrives
    pending --> expired: matched, but the student had left from_offering (safety net)
    pending --> cancelled: POST .../cancel, or the student dropped from_offering
```

`GET` lets a student whose request was `pending` check later whether it went through.

### 7.3 What `POST /swap-requests` does, step by step

Everything below runs in **one transaction**. If any step fails, no request is saved and no registration moves.

1. **Lock both offerings, lowest id first** (`SELECT ... FOR UPDATE`). From here on, every request involving
   these two offerings runs one at a time.
2. **Look up the idempotency key.** If it was used before: the same request gets the stored one back (`200`); a
   different request gets `409`. This comes *before* validation on purpose. If Asha's request has executed and
   her app retries it, she no longer holds X. Validating first would answer "you don't hold X" (`409`) to a
   request that actually succeeded.
3. **Validate**: the student holds `from`, and `to` exists and is in the same course.
4. **Insert** the request as `pending`. `ON CONFLICT (idempotency_key) DO NOTHING` covers two copies of the
   same request racing. The partial unique index (section 7.5) turns a second pending request into `409`.
5. **Look for a match** (`execute_matching_swap`): pending requests going the other way (Y→X), oldest first.
   For each one:
   * Does the partner still hold Y? If not, mark that request `expired` and try the next one.
   * If yes, move both registrations (`move_registration`, `main.py:438`), mark both requests `executed`, and
     stop.

Step 5 **checks, then acts**: "does the partner still hold Y?", then "move them". In section 6.3, splitting the
check from the act was exactly the bug. Here it's safe, because both offering locks are held from the check to
the act, so no register, drop or other swap on X or Y can change anything in between. The rule isn't "never
check then act". It's **never let the state change between the check and the act**.

`move_registration` and the "mark both executed" step also check that they changed exactly the rows they
expected (one registration each, two requests). If not, they raise an error and the whole transaction rolls
back. With the locks in place that can't happen, but if a future change breaks the locking, the result is a loud
error instead of a half-done swap.

Here are Asha and Ravi submitting at the same moment:

```mermaid
sequenceDiagram
    participant A as Asha (X→Y)
    participant P as PostgreSQL
    participant R as Ravi (Y→X)
    A->>P: lock X, lock Y
    R->>P: lock X ... waits for Asha
    A->>P: insert request (pending), no opposite request found
    A->>P: COMMIT (locks released)
    P-->>R: lock X, lock Y granted
    R->>P: insert request, finds Asha's committed request
    R->>P: move both registrations, mark both executed
    R->>P: COMMIT
```

### 7.4 What the locks prevent

| Problem | Without the locks | How the locks fix it |
|---|---|---|
| **Missed match** | Asha and Ravi submit together. Neither can see the other's uncommitted request, so both stay `pending` forever. Nothing crashes; the bug is silent. | The second request waits, then sees the first one's committed request and matches it. |
| **Double claim** | Ravi and Meera (both Y→X) find Asha's pending request at the same time, and both try to swap with her. | They run one at a time, so the second sees Asha's request is already `executed`. |
| **Deadlock** | Two swaps, or a swap and a register, lock rows in different orders. | Every operation locks offerings first, lowest id first (section 6.4). Swaps touch two offerings, so the "lowest id first" part matters here. |
| **Retry during a swap** | Two copies of one request both miss the key lookup; the second then fails validation because the first already swapped. | The lookup happens after the locks, so the second copy sees the first one's result. |

The trade-off: a swap briefly blocks registrations into X and Y while it holds the locks. It's a few
milliseconds per swap, and in return the system is simple and correct. Week 4's load tests will measure the
actual cost.

### 7.5 One pending request per offering: the partial unique index

```sql
CREATE UNIQUE INDEX uq_swap_one_pending ON swap_requests (student_id, from_offering_id)
    WHERE status = 'pending';
```

A normal `UNIQUE` applies to every row. A **partial** unique index only counts rows that match its `WHERE`.
Here, a student can't have two *pending* requests giving up the same offering, so two of their requests can
never both execute. Finished requests (`executed`, `cancelled`, `expired`) stay as history and don't block new
ones. Without the `WHERE`, an old expired X→Y request would stop Asha from ever asking to swap X again.

A student holds one offering per course, so in practice this means one pending swap per course. The one gap is
in section 10.

### 7.6 How the swap is tested

`tests/test_swap_requests.py` sends one request at a time and checks the logic:
* the index rules, directly in SQL;
* creating and reading requests, retries with the same key, and every validation error;
* matching: a swap between two **full** offerings (seat counts stay at 1 and 1), same-direction requests not
  matching, the oldest request matched first, a stale partner expired and skipped, and a retry after the swap
  not swapping anyone back.

`tests/test_concurrency.py` checks behavior under real concurrency (how it works is in section 8.3). Each test
was also run with the offering locks **removed**, to see what it really guards:

| Test | With the locks | Without the locks | What it really guards |
|---|---|---|---|
| `test_outsiders_cannot_take_a_seat_during_a_swap`: two full offerings swap while 20 outsiders try to register | Swap executed, all 20 outsiders get 409, seats stay 1 and 1 | Still passes | The design: a swap never frees a seat. It would catch a switch to drop-then-register. |
| `test_opposite_requests_never_miss_each_other`: 10 students go X→Y and 10 go Y→X at once | All 20 executed | **Failed every run** (1–2 requests got 500) | The locks. Without them, two requests claim the same partner. |
| `test_simultaneous_retries_apply_the_swap_once`: one request sent 20 times at once | One 201, nineteen 200s, one swap | Still passed | That retries never apply twice. It is weak at catching the lock-before-lookup order, because that timing window is tiny. |

Without the locks, the 500s were not corrupted data. `move_registration` found that a partner had already been
moved, raised an error, and the transaction rolled back. The database stayed correct even with the main
protection removed: defense in depth again.

### 7.7 Cancelling a request

`POST /swap-requests/{id}/cancel` withdraws a pending request.

| Answer | When |
|---|---|
| `200`, status `cancelled` | It was pending, and now it's cancelled. Cancelling again gives the same answer, so a retried cancel is harmless. |
| `409` | Too late: it was already `executed` (the student has moved) or `expired` |
| `404` | No such request |

**Why cancel takes the course locks.** Cancel locks every offering of the course (`lock_course`), the same as
creating a request. Without that, a cancel could change a request while a swap was halfway through using it:
the swap had already read it as `pending` and put it in a cycle. Two things went wrong when the lock was removed
on purpose (3 of 5 runs of `test_cancels_racing_the_requests_that_would_match_them` failed):
* the swap then found it couldn't mark the request `executed` and answered **500**;
* worse, a student was told **"cancelled" while actually being moved**.

With the lock, cancel and swap take turns. After getting the lock, cancel reads the request again, because a
swap may have executed it while cancel was waiting.

**A drop cancels too.** When a student drops an offering, their pending requests to give it up are cancelled
in the same transaction. Those requests could never run anyway. Before this change they sat as `pending` until
some later swap search marked them `expired`. Now that a drop cleans up after itself, expiry is a safety net
for registrations removed outside the API. Expiry also covers requests that clash with a course the student has
registered for since asking (section 6.5).

---

## 8. The tests

Run them with `/run-tests` in Claude Code, or `.venv\Scripts\python.exe -m pytest -v`. There are 61 tests in 6
files. The full run takes about a minute, mostly the concurrency tests.

### 8.1 `tests/conftest.py`: shared setup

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
| `test_unknown_student_is_rejected_and_seat_returned` | Same leak, through the foreign-key path |
| `test_drop_frees_the_seat` | Drop deletes the row but doesn't free the seat (and checks that someone else can then take it) |
| `test_dropping_twice_frees_only_one_seat` | Repeating a drop frees an extra seat |

`@pytest.mark.parametrize` runs one test function several times with different inputs. That's why
`test_invalid_student_is_not_inserted`, with 4 invalid payloads, shows up as 4 separate tests.

The swap tests (`tests/test_swap_requests.py` and the swap tests in `tests/test_concurrency.py`) are described
in section 7.6.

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

### 8.4 What the tests do **not** prove

* The register race depends on timing, so a pass lowers the risk rather than proving correctness. The CHECK
  constraint is the backup.
* No test races a register against a drop.
* The simultaneous-retries swap test passes even without the offering locks, so it doesn't prove that the
  idempotency key is looked up after the locks (section 7.6). Proving that would need the forced-timing trick.
* The swap tests that run one request at a time share one transaction, so every request gets the same
  `created_at` (PostgreSQL's `now()` is the transaction's start time). The "oldest first" test is really decided
  by the `id` tie-breaker. In the running app each request is its own transaction, so `created_at` differs.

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

**Exercise D.** In `create_swap_request`, replace the two-line `for` loop that locks both offerings with `pass`.
Then run only the concurrency tests: `.venv\Scripts\python.exe -m pytest tests/test_concurrency.py`.
<details><summary>Answer</summary>

`test_opposite_requests_never_miss_each_other` fails, usually with one or two 500s among the 20 responses. Two
requests claimed the same partner. The second one's `move_registration` found the partner already moved,
raised an error, and its transaction rolled back. The other two swap tests still pass (section 7.6 explains
why). Run it a few times: the count of 500s changes from run to run, because it depends on timing.
</details>

When you're done:
```powershell
git restore main.py
git switch main
git branch -D break-it
```

---

## 10. Known gaps (honest list)

Know these. An interviewer will respect you for naming them yourself.

1. **Concurrency is mostly tested.** Register-vs-register, drop-vs-drop, register-vs-drop (section 8.3), swaps
   (section 7.6) and cancel-vs-swap (section 7.7) are tested. Section 8.4 lists the weak spots.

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
   `POST /swap-requests` checks both when a request is created, and the swap checks again that the partner still
   holds their offering at execution time (section 7.3). A raw SQL insert could still break them.

4. **Few GET endpoints.** Only swap requests can be read through the API (`GET /swap-requests/{id}`).
   Everything else is visible only through psql or the tests.

5. **Fixed: no cancel, and drop left pending requests behind.** A student couldn't withdraw a pending request,
   and after a drop the old request sat as `pending` until a later swap search marked it `expired`. Both are
   handled now (section 7.7). Anyone who knows a request's id can cancel it, because the system has no logins
   by design.

6. **Fixed: slot clashes weren't detected.** Registers and swaps that would give a student two classes at the same
   time are now refused (section 6.5). One limit is left: if a clash appears in the instant between finding a cycle and
   moving its students, the new request stays `pending` even if another cycle would have worked. The next request in
   the course searches again.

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
| Stale request | A pending request that can no longer run because the student left the offering they offered |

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
   Two transactions each waiting on the other's lock. We always lock offerings, then students, then touch
   registrations, and lock several rows of a kind lowest id first. One consistent order can't form a cycle.

6. **How do your tests avoid touching real data?**
   Each test runs inside a transaction that is always rolled back, in a separate `seatswap_test` schema built
   fresh from `schema.sql`. The API uses the same connection through FastAPI's dependency override.

7. **What do your tests not cover?**
   A register racing a drop, and the lock-before-lookup order for retries (section 8.4). Then explain how the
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
    The swap never frees a seat. It moves both registrations in one transaction and never changes `seats_taken`,
    so there is no moment when either offering has room. It also works when both offerings are full, which
    drop-then-register never could.

11. **Two opposite swap requests arrive at the same moment. How do you make sure they match?**
    Both lock the two offerings first, lowest id first, so they run one after the other. The second one then
    sees the first one's committed request and matches it. Searching before locking would let both find
    nothing and stay pending forever, with no error to show it.

12. **What happens if a client retries a swap request?**
    The idempotency key is looked up first. The same request gets the stored one back (`200`), even if the swap
    has executed since. The same key with a different request gets `409`, because returning the stored request
    would silently tell the client a request it never made was saved.

13. **You check "does the partner still hold the offering?" and then act on it. Isn't that a race?**
    Only if the state can change in between. Both offering locks are held from the check to the act, so no
    register, drop or swap on those offerings can run in the middle. The checks on how many rows each update
    changed are a backstop: if the locking ever broke, the swap would fail and roll back instead of half-running.

14. **How do you stop a student from having two classes at once, even if both requests arrive together?**
    An exclusion constraint on the class times refuses overlapping rows for one student. Checking in Python isn't
    enough: the two requests touch different courses, so neither sees the other's uncommitted registration.

15. **If the constraint guarantees it, why also lock the student's row?**
    The constraint keeps the data right, but two simultaneous inserts can deadlock on it, and one gets a 500. The
    lock makes them take turns, so the loser gets a clear 409.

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
