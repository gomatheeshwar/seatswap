---
name: run-tests
description: Run the SeatSwap pytest suite and summarize the results in beginner-friendly terms. Use when the user asks to run the tests, check whether the code works, or confirm a task is done.
---

# Run the SeatSwap tests

1. From the repo root, run the suite with the project's virtual environment:

   ```powershell
   .venv\Scripts\python.exe -m pytest -v
   ```

   Use `python -m pytest` (not bare `pytest`): it puts the repo root on the import path,
   which the tests need to import `main` and `db`.

2. Show the user the pytest output, ending with the pass/fail summary line.

3. If everything passes, say so plainly with the count (for example, "17 passed").

4. If anything fails, for each failure:
   - name the test and the file and line where it failed,
   - explain the cause in beginner terms,
   - suggest a fix to the code under test, but do not apply it unless asked.

5. Common setup failures and what they mean:
   - "connection refused" or "could not connect to server": the local PostgreSQL 17 service is not running.
   - "password authentication failed": the database settings in `.env` are wrong. Tell the user to check
     the file against `.env.example`; never open or print `.env` yourself.
   - `ModuleNotFoundError`: a dependency is missing from `.venv`, or pytest was not run as `python -m pytest`.

## Rules

- Never edit, skip, or delete a test to make it pass.
- Never read or print `.env` or any password.
- This skill only runs and reports. Do not change code unless the user asks.
