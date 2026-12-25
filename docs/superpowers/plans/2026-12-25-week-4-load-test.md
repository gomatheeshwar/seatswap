# Week 4 load test Implementation Plan

> **For agentic workers:** built in one session with superpowers:executing-plans. Steps use checkbox syntax.

**Goal:** Measure whether snipers can take a seat during a trade, and how many trades per second the one lock allows.

**Architecture:** `run.py` fills a throwaway schema, starts the real server on a free port, runs Locust as a separate
process, then checks the database. Locust reads the students and classes from a JSON file and writes its numbers to
another. The seat results come from the database, not from Locust.

**Tech Stack:** Locust 2.48.0, uvicorn, psycopg, pytest.

**Spec:** `docs/superpowers/specs/2026-12-25-week-4-load-test-design.md`

## Global Constraints

- Schema `seatswap_loadtest` only, dropped afterwards. Never `public`.
- Below PostgreSQL's 100 connections. Runs go one after another, each about a minute at most.
- After every run: seat counts match, no overbooking, no clashes, no 500s.
- Registrations are written only through `ledger.py`.

## Review Focus

- A run where some pairs never finished must fail, not report fewer trades.
- A run where no sniper ever tried must fail, not report "0 sniped".
- Server errors must fail the run, not disappear into an average.
- A schema left by a killed run must not break the next one.
- Broken seat counts or clashes must be reported by the rule check.

## Task 1: the world and the rule check

Files: create `loadtest/world.py`, `tests/test_loadtest.py`.

Produces: `sniper_world(conn, pairs) -> dict`, `speed_world(conn, pairs, pending, newcomers) -> dict`,
`broken_rules(conn) -> list[str]`, `sniper_result(conn, world) -> dict` (`traded`, `without_seat`, `sniped`).

- [ ] Tests: a fresh world breaks no rule and every traded class is full; a wrong seat count and a clash are each
      reported; `sniper_result` counts a finished trade, a lost seat and a sniped seat.
- [ ] Implement, run `pytest tests/test_loadtest.py`.

## Task 2: Locust users and the runner

Files: create `loadtest/locustfile.py`, `loadtest/run.py`.

- [ ] Users: `Sniper`, `ManualPair`, `SwapPair`, `Trader`, `Newcomer`.
- [ ] `run.py sniper`, `run.py speed`, `run.py registers`; `--quick` for a smoke run. Each saves
      `loadtest/results/<name>.json`.
- [ ] Smoke run each one.

## Task 3: measure

- [ ] Sniper runs: SeatSwap, and the WhatsApp way with pauses of 0, 1 and 5 s, repeated.
- [ ] Speed: 1 and 20 traders with 0, 500 and 2,000 requests pending. Registers: with 0, 20 and 60 traders.
- [ ] If something needs a fix, bring the numbers to the author first.

## Task 4: docs

- [ ] README, `docs/HOW_IT_WORKS.md` (sections 7.6, 8, 10), AGENTS.md status. Full test suite.
