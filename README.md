# SeatSwap

An engine that lets students trade course seats without anyone else being able to take a seat halfway through.

## The problem

At VIT, students register for classes first come, first served. If you miss the teacher or time you wanted, you find
someone to trade with, usually in a WhatsApp group. Both of you drop, then each grabs the other's seat. For a moment
those seats are free, and students who keep refreshing popular classes take them. You can end up with neither class.

SeatSwap does the whole trade in one database transaction. Either everyone moves or nobody does, and no seat is ever
free in between. It also finds circles of up to five students (A wants B's seat, B wants C's, C wants A's), including
trades between different courses, and it moves a course's theory and lab together.

It is a standalone project. It does not connect to VIT's real system and never handles college passwords.

## Does it work?

**Can a sniper take a seat during a trade?** 40 pairs of students trade seats in 80 full classes, while 160 others keep
trying to get into those classes about once a second. We ran it the WhatsApp way (both drop, wait a moment, then
register for each other's class) and with SeatSwap:

| How they trade | Trades completed | Traders left with neither seat | Seats sniped |
|---|---|---|---|
| **SeatSwap** | **40 of 40** | **0** | **0** |
| WhatsApp way, no wait at all | 37 of 40 | 3 | 3 |
| WhatsApp way, 1 second wait | 0 of 40 | 79 | 79 |
| WhatsApp way, 5 second wait | 0 of 40 | 80 | 80 |

With no wait, the result is down to luck: over eight runs, some while the laptop was busy with other work, between 14 and
39 of the 40 trades worked. The table shows the latest run. The other rows came out the same in all eight, except that
with a 1 second wait two of the runs, this one included, lost 79 seats and the others 80.

**How fast is it?** Trade requests run one at a time, and each new one searches all the pending ones. A finished two-way
trade takes two requests.

| Requests already pending | Trade requests per second | Typical wait, 20 pairs at once |
|---|---|---|
| 0 | 226 | 83 ms |
| 500 | 127 | 150 ms |
| 2,000 | 89 | 210 ms |

Ordinary registrations keep working meanwhile. A registration typically took 57 ms with no trades, 50 ms with 20 pairs
trading non-stop and 49 ms with 60, so the typical wait shows no slowdown. The slowest ones do suffer: with 60 pairs,
1 in 20 took 0.20 seconds or more, against 0.12 seconds with no trades.

**What the numbers don't say.** The server, the database and the simulated students shared one Windows laptop, and each
row is one short run, so treat the speeds as rough: an earlier run the same day, with other programs open, managed only
126 trade requests per second with none pending and 52 with 2,000. The waits of 0, 1 and 5 seconds and two eager snipers
per class are our assumptions, not measurements of real students. After every run a check confirmed that seat counts
were right, no class was overbooked, no student had two classes at once, and no request got a server error.

## How it works

```mermaid
flowchart LR
    S[Students] -->|HTTP| A["FastAPI<br/>main.py"]
    A -->|"ask for or cancel a trade"| T["trading.py<br/>trade requests"]
    A -->|"take or give back seats"| L["ledger.py<br/>the only code that moves seats"]
    A -->|"is it a complete unit?"| U["units.py<br/>theory and lab rules"]
    T -->|"is it a complete unit?"| U
    T -->|"is there a circle?"| C["cycles.py<br/>shortest circle, up to 5 students"]
    T -->|"move everyone in the circle"| L
    L --> P[("PostgreSQL<br/>refuses overbooking and clashes")]
```

A trade request says "I hold this, I want that". When a new request completes a circle, everyone in it moves at once:

```mermaid
sequenceDiagram
    participant A as Asha (has X, wants Y)
    participant S as SeatSwap
    participant R as Ravi (has Y, wants X)
    A->>S: trade X for Y
    S-->>A: pending
    R->>S: trade Y for X
    Note over S: one transaction: both move,<br/>and the seat counts never change
    S-->>R: executed
    A->>S: how is my request?
    S-->>A: executed
```

- **The database has the last word.** Constraints refuse an overbooked class, two classes of one course, and two classes
  at the same time, even if the Python code has a bug.
- **Trade requests take turns** on one lock, so two requests that complete each other can't miss each other.
- **Retries are safe.** Each request carries a key, and sending it twice applies it once.

[docs/HOW_IT_WORKS.md](docs/HOW_IT_WORKS.md) explains every part, the decisions behind it and the known gaps.

## Run it

You need Python 3.13 and PostgreSQL 17, with an empty database named `seatswap`. In PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env    # then put your PostgreSQL password in .env
.venv\Scripts\python.exe -c "import db; c = db.get_connection(); db.load_schema(c); c.commit()"
.venv\Scripts\python.exe -m uvicorn main:app
```

Open http://127.0.0.1:8000/docs to try it in the browser.

Tests: `.venv\Scripts\python.exe -m pytest`. They use their own schemas and never touch your data.

Load tests, which also use their own schema:

```powershell
.venv\Scripts\python.exe -m pip install -r loadtest\requirements.txt
.venv\Scripts\python.exe loadtest\run.py sniper      # or: speed, registers
```

## Not included

Logins, credit limits, prerequisites and a frontend. Anyone who can reach the API can act for any student, so it is an
engine to build into a registration system, not a finished one.
