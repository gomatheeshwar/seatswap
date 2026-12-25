"""Run the load tests against a real server on a throwaway schema.

    .venv\\Scripts\\python.exe loadtest\\run.py sniper      # trades under attack, SeatSwap against the WhatsApp way
    .venv\\Scripts\\python.exe loadtest\\run.py speed       # trades per second
    .venv\\Scripts\\python.exe loadtest\\run.py registers   # do waiting trades slow down registers?

Add --quick for a short check that everything works; its numbers mean nothing.
Results are saved in loadtest/results/. The dev data in the public schema is never touched.
"""

import argparse
import ctypes
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
SCHEMA = "seatswap_loadtest"
# Every connection this process opens, the server's included, uses only this schema.
os.environ["PGOPTIONS"] = f"-c search_path={SCHEMA}"

import uvicorn  # noqa: E402

import world as worlds  # noqa: E402
from db import get_connection, load_schema  # noqa: E402
from main import app  # noqa: E402


@contextmanager
def fresh_schema():
    with get_connection() as conn:
        conn.execute(f"DROP SCHEMA IF EXISTS {SCHEMA} CASCADE")  # left by a run that was killed
        conn.execute(f"CREATE SCHEMA {SCHEMA}")
        load_schema(conn)
        conn.commit()
        try:
            yield conn
        finally:
            conn.rollback()
            conn.execute(f"DROP SCHEMA {SCHEMA} CASCADE")
            conn.commit()


@contextmanager
def server():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    running = uvicorn.Server(
        # The default closes idle connections after 5 s, just as a pair that paused 5 s sends its request.
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", timeout_keep_alive=60)
    )
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    while not running.started:
        if not thread.is_alive():
            sys.exit("The server did not start")
        time.sleep(0.05)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        running.should_exit = True
        thread.join(60)  # requests still running need the schema, which is dropped next
        if thread.is_alive():
            sys.exit("The server did not finish its requests")


def locust(host, world, users, seconds, **settings):
    """Run Locust in its own process with these users, and return what it measured."""
    with tempfile.TemporaryDirectory() as folder:
        given, result = Path(folder, "world.json"), Path(folder, "result.json")
        given.write_text(json.dumps({**world, "users": users, **settings}), encoding="utf-8")
        count = str(sum(users.values()))
        done = subprocess.run(
            [
                sys.executable, "-W", "ignore", "-m", "locust", "-f", str(HERE / "locustfile.py"),
                "--headless", "--host", host, "-u", count, "-r", count, "-t", f"{seconds}s",
                "--stop-timeout", "10", "--only-summary", "--exit-code-on-error", "0",
            ],
            env={**os.environ, "LOADTEST_WORLD": str(given), "LOADTEST_RESULT": str(result)},
            capture_output=True,
            text=True,
        )
        if done.returncode or not result.exists():
            sys.exit(f"Locust failed:\n{done.stderr[-3000:]}")
        if "CPU usage" in done.stderr:
            print("  warning: Locust itself was short of CPU, so these numbers are too low")
        return json.loads(result.read_text(encoding="utf-8"))


def check(conn, measured):
    """Stop if the run broke a rule or a request failed: its numbers would mean nothing."""
    problems = worlds.broken_rules(conn) + measured["crashes"]
    problems += [f"{r['failures']} failed: {n}" for n, r in measured["requests"].items() if r["failures"]]
    if measured["outcomes"].get("trade not executed"):
        problems.append("a trade that should have run did not")
    if problems:
        sys.exit("RUN FAILED: " + "; ".join(problems))


def run_snipers(way, pause, pairs, spread):
    with fresh_schema() as conn:
        world = worlds.sniper_world(conn, pairs)
        conn.commit()
        conn.execute("ANALYZE")
        conn.commit()
        users = {way: pairs, "Sniper": len(world["snipers"])}
        with server() as host:
            measured = locust(host, world, users, spread + pause + 4, pause=pause, spread=spread)
        check(conn, measured)
        finished = measured["outcomes"].get("pairs finished", 0)
        tries = measured["requests"].get("snipe", {}).get("count", 0)
        if finished != pairs or tries < len(world["snipers"]):
            sys.exit(f"RUN FAILED: {finished} of {pairs} pairs finished, {tries} sniper tries")
        return {"way": way, "pause_s": pause, **worlds.sniper_result(conn, world), "sniper_tries": tries}


def run_speed(traders, pending, newcomers, seconds):
    with fresh_schema() as conn:
        world = worlds.speed_world(conn, max(traders, 1), pending, newcomers * (seconds + 15))
        conn.commit()
        conn.execute("ANALYZE")
        conn.commit()
        with server() as host:
            measured = locust(host, world, {"Trader": traders, "Newcomer": newcomers}, seconds)
        check(conn, measured)
        row = {"traders": traders, "pending": pending}
        for name in ("trade", "register"):
            if name in measured["requests"]:
                numbers = {k: v for k, v in measured["requests"][name].items() if k != "failures"}
                row |= {f"{name}_{key}": value for key, value in numbers.items()}
        return row


def stay_awake():
    """Keep Windows from going to sleep until this process ends. A run that sleeps measures nonsense."""
    if os.name == "nt":
        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED: a laptop also sleeps when its screen turns off.
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x1 | 0x2)


def main():
    parser = argparse.ArgumentParser(description="SeatSwap load tests")
    parser.add_argument("test", choices=["sniper", "speed", "registers"])
    parser.add_argument("--quick", action="store_true", help="a short check; the numbers mean nothing")
    args = parser.parse_args()
    quick = args.quick
    stay_awake()

    if args.test == "sniper":
        plan = [("SwapPair", 0), ("ManualPair", 0), ("ManualPair", 1), ("ManualPair", 5)]
        if quick:
            plan = [("SwapPair", 0), ("ManualPair", 1)]
        runs = [
            lambda way=way, pause=pause: run_snipers(way, pause, 5 if quick else 40, 3 if quick else 8)
            for way, pause in plan
        ]
    elif args.test == "speed":
        plan = [(1, 0)] if quick else [(t, p) for p in (0, 500, 2000) for t in (1, 20)]
        runs = [lambda t=t, p=p: run_speed(t, p, 0, 3 if quick else 10) for t, p in plan]
    else:
        plan = [2] if quick else [0, 20, 60]
        runs = [lambda t=t: run_speed(t, 20 if quick else 500, 20, 3 if quick else 10) for t in plan]

    rows = []
    for run in runs:
        rows.append(run())
        print(json.dumps(rows[-1]), flush=True)
    if not quick:
        folder = HERE / "results"
        folder.mkdir(exist_ok=True)
        (folder / f"{args.test}.json").write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
