#!/usr/bin/env python
"""Drive a disposable SeatSwap server for verification. Usage is in SKILL.md next to this file.

Every run gets its own port and its own PostgreSQL schema (seatswap_verify_<run id>) in the
database named by .env, so it never touches the real data in the public schema. Evidence is
written under <temp>/seatswap-verify/<run id>/evidence and is kept by cleanup.
"""

import argparse
import ctypes
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from psycopg import sql
from psycopg.rows import dict_row

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from db import get_connection, load_schema  # noqa: E402  (loads .env; never print its values)

ROOT = Path(tempfile.gettempdir()) / "seatswap-verify"
CURRENT = ROOT / "current"
CODE_FILES = (
    "main.py", "trading.py", "cycles.py", "db.py", "ledger.py", "units.py", "schema.sql",
    "seeds/vit_timetable.sql",
)
SCHEMA_PREFIX = "seatswap_verify_"
READY_TIMEOUT = 30


# ---------- run state ----------


def run_dir(run_id: str) -> Path:
    return ROOT / run_id


def load_state(run_id: str | None) -> dict:
    if run_id is None:
        if not CURRENT.exists():
            sys.exit("No current run. Start one with: verify.py launch")
        run_id = CURRENT.read_text().strip()
    path = run_dir(run_id) / "state.json"
    if not path.exists():
        sys.exit(f"No run named {run_id!r} under {ROOT}")
    return json.loads(path.read_text())


def save_state(state: dict) -> None:
    # Write then rename, so a reader (wait, doctor) never sees a half-written file.
    path = run_dir(state["run_id"]) / "state.json"
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, indent=2))
    for _ in range(50):
        try:
            os.replace(temporary, path)
            return
        except PermissionError:  # Windows: a reader has state.json open right now
            time.sleep(0.05)
    os.replace(temporary, path)


def code_fingerprint() -> str:
    digest = hashlib.sha256()
    for name in CODE_FILES:
        digest.update((REPO / name).read_bytes())
    return digest.hexdigest()[:12]


def git_head() -> str:
    head = subprocess.run(
        ["git", "rev-parse", "--short", "HEAD"], cwd=REPO, capture_output=True, text=True
    ).stdout.strip()
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--", *CODE_FILES], cwd=REPO, capture_output=True, text=True
    ).stdout.strip()
    return head + ("+uncommitted" if dirty else "")


# ---------- processes and ports ----------


def pid_alive(pid: int | None) -> bool:
    if not pid:
        return False
    if os.name == "nt":
        # Never use os.kill(pid, 0) on Windows: it terminates the process.
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def process_started(pid: int | None) -> str | None:
    """When this process started, or None if it isn't running. Windows gives the pid of a finished
    program to a new one, so only the pid and this time together say that it is still the same program."""
    if not pid_alive(pid):
        return None
    if os.name != "nt":
        ps = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True)
        return ps.stdout.strip() or None
    kernel32 = ctypes.windll.kernel32
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.GetProcessTimes.argtypes = [ctypes.c_void_p] + [ctypes.c_void_p] * 4
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    created, exited, kernel, user = (ctypes.c_ulonglong() for _ in range(4))
    ok = kernel32.GetProcessTimes(
        handle, *(ctypes.byref(field) for field in (created, exited, kernel, user))
    )
    kernel32.CloseHandle(handle)
    return str(created.value) if ok else None


def own_pids(state: dict) -> list[int]:
    """The processes this run started that are still running, and not another program with the same pid."""
    return [
        state[key]
        for key in ("server_pid", "pid")
        if state.get(f"{key}_started") and process_started(state.get(key)) == state[f"{key}_started"]
    ]


def parent_pid(pid: int) -> int | None:
    """The parent of a process (Windows only). Needed because .venv\\Scripts\\python.exe is a
    launcher: the real server is its child, and the child is what listens on the port."""
    if os.name != "nt":
        return None

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_char * 260),
        ]

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
    kernel32.Process32First.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
    kernel32.Process32Next.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    snapshot = kernel32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    entry = ProcessEntry()
    entry.dwSize = ctypes.sizeof(ProcessEntry)
    found = None
    ok = kernel32.Process32First(snapshot, ctypes.byref(entry))
    while ok:
        if entry.th32ProcessID == pid:
            found = entry.th32ParentProcessID
            break
        ok = kernel32.Process32Next(snapshot, ctypes.byref(entry))
    kernel32.CloseHandle(snapshot)
    return found


def listening_pid(port: int) -> int | None:
    """The pid listening on 127.0.0.1:<port>, or None if nobody is (Windows only)."""
    if os.name != "nt":
        return None
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1].endswith(f":{port}") and parts[3] == "LISTENING":
            return int(parts[4])
    return None


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def stop_process(pid: int) -> None:
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        os.kill(pid, 15)
    deadline = time.monotonic() + 10
    while pid_alive(pid) and time.monotonic() < deadline:
        time.sleep(0.2)


# ---------- HTTP ----------


def http(method: str, url: str, body: dict | None = None) -> tuple[int, object]:
    data = None if body is None else json.dumps(body).encode()
    request = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        request.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            status, raw = response.status, response.read()
    except urllib.error.HTTPError as error:
        status, raw = error.code, error.read()
    text = raw.decode("utf-8", errors="replace")
    try:
        return status, json.loads(text) if text else None
    except json.JSONDecodeError:
        return status, text


def parse_fields(fields: list[str]) -> dict | None:
    """key=value is a string; key:=value is raw JSON (numbers, true/false, null)."""
    if not fields:
        return None
    body = {}
    for field in fields:
        if ":=" in field:
            key, raw = field.split(":=", 1)
            body[key] = json.loads(raw)
        elif "=" in field:
            key, value = field.split("=", 1)
            body[key] = value
        else:
            sys.exit(f"Field {field!r} must be key=value (string) or key:=value (JSON)")
    return body


# ---------- evidence ----------


def write_evidence(state: dict, label: str, record: dict) -> Path:
    folder = Path(state["evidence_dir"])
    number = len(list(folder.glob("[0-9][0-9][0-9]-*.json"))) + 1
    slug = re.sub(r"[^A-Za-z0-9]+", "-", label).strip("-")[:60] or "step"
    path = folder / f"{number:03}-{slug}.json"
    record = {"run_id": state["run_id"], "at": datetime.now().isoformat(timespec="seconds"), **record}
    path.write_text(json.dumps(record, indent=2, default=str))
    return path


# ---------- commands ----------


def connect_to_schema(schema: str, read_only: bool = False):
    conn = get_connection()
    conn.read_only = read_only
    conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
    return conn


def seed_sentinel(conn, run_id: str) -> int:
    """A cancelled swap request only this run's schema holds, so doctor can prove the server reads it."""
    student = conn.execute(
        "INSERT INTO students (reg_no, name) VALUES ('__VERIFY__', 'verification sentinel') RETURNING id"
    ).fetchone()[0]
    course = conn.execute(
        "INSERT INTO courses (code, title) VALUES ('__VERIFY__', 'verification sentinel') RETURNING id"
    ).fetchone()[0]
    offerings = [
        conn.execute(
            """
            INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
            VALUES (%s, %s, '__VERIFY__', 0) RETURNING id
            """,
            (course, faculty),
        ).fetchone()[0]
        for faculty in ("__VERIFY_A__", "__VERIFY_B__")
    ]
    return conn.execute(
        """
        INSERT INTO swap_requests (student_id, from_offering_id, to_offering_id, status, idempotency_key)
        VALUES (%s, %s, %s, 'cancelled', %s) RETURNING id
        """,
        (student, offerings[0], offerings[1], f"verify-sentinel-{run_id}"),
    ).fetchone()[0]


def doctor_checks(state: dict) -> list[tuple[str, bool, str]]:
    checks = []
    checks.append(("run is live", state["status"] == "running", f"status={state['status']}"))
    server = state.get("server_pid") or state.get("pid")
    checks.append(("server process alive", pid_alive(server), f"pid={server}"))
    if os.name == "nt":
        owner = listening_pid(state["port"])
        checks.append(
            ("port owned by this run", owner is not None and owner == state.get("server_pid"),
             f"port {state['port']} listener pid={owner}")
        )
    try:
        status, body = http("GET", f"{state['base_url']}/swap-requests/{state['sentinel_id']}")
        ours = status == 200 and isinstance(body, dict) and body.get(
            "idempotency_key"
        ) == f"verify-sentinel-{state['run_id']}"
        checks.append(("server reads this run's schema", ours, f"GET sentinel -> {status}"))
    except OSError as error:
        checks.append(("server reads this run's schema", False, f"no answer: {error}"))
    same_code = code_fingerprint() == state["code_fingerprint"]
    checks.append(
        ("code unchanged since launch", same_code, "relaunch to pick up edits" if not same_code else state["git"])
    )
    return checks


def cmd_launch(args) -> None:
    run_id = args.run_id or datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", run_id):
        sys.exit("--run-id must be lowercase letters, digits and dashes (at most 41 characters)")
    folder = run_dir(run_id)
    if folder.exists():
        sys.exit(f"Run {run_id!r} already exists under {ROOT}; choose another id.")
    (folder / "evidence").mkdir(parents=True)
    port = free_port()
    state = {
        "run_id": run_id,
        "schema": SCHEMA_PREFIX + run_id.replace("-", "_"),
        "port": port,
        "base_url": f"http://127.0.0.1:{port}",
        "pid": None,
        "status": "launching",
        "evidence_dir": str(folder / "evidence"),
        "git": git_head(),
        "code_fingerprint": code_fingerprint(),
    }
    save_state(state)  # saved before anything is created, so cleanup can always undo a failed launch
    CURRENT.write_text(run_id)

    with get_connection() as conn:
        conn.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(state["schema"])))
        conn.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(state["schema"])))
        load_schema(conn)
        state["sentinel_id"] = seed_sentinel(conn, run_id)
    save_state(state)

    print(f"run {run_id}: starting server", flush=True)
    env = dict(os.environ, PGOPTIONS=f"-c search_path={state['schema']}")
    log = open(folder / "evidence" / "server.log", "ab")
    command = [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port)]
    # The server is this command's child and lives exactly as long as it does. Run launch where it may
    # keep running (a background task or a second terminal): a server detached from its caller gets
    # reaped by agent harnesses that clean up untracked processes.
    process = subprocess.Popen(command, cwd=REPO, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log)
    state["pid"] = process.pid
    state["pid_started"] = process_started(process.pid)
    state["status"] = "running"
    save_state(state)

    deadline = time.monotonic() + READY_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            break
        owner = listening_pid(port)
        ours = owner is not None and (owner == process.pid or parent_pid(owner) == process.pid)
        if ours and state.get("server_pid") != owner:
            state["server_pid"] = owner  # the launcher itself, or its child: both are ours
            state["server_pid_started"] = process_started(owner)
            save_state(state)
        if all(ok for _, ok, _ in doctor_checks(state)):
            print(json.dumps({key: state[key] for key in ("run_id", "base_url", "schema", "evidence_dir", "git")}, indent=2))
            print("READY", flush=True)
            code = process.wait()  # serve until cleanup (or Ctrl+C) stops the server
            print(f"server exited with code {code}; run verify.py cleanup --run {run_id} if not done yet")
            return
        time.sleep(0.3)

    for name, ok, detail in doctor_checks(state):
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}", file=sys.stderr)
    print("Launch failed. Last lines of server.log:", file=sys.stderr)
    print("\n".join((folder / "evidence" / "server.log").read_text(errors="replace").splitlines()[-20:]), file=sys.stderr)
    cmd_cleanup(argparse.Namespace(run=run_id))
    sys.exit(1)


def cmd_doctor(args) -> None:
    state = load_state(args.run)
    checks = doctor_checks(state)
    for name, ok, detail in checks:
        print(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}")
    print(f"run {state['run_id']} at {state['base_url']}, schema {state['schema']}")
    if not all(ok for _, ok, _ in checks):
        sys.exit(1)


def cmd_wait(args) -> None:
    """Block until the run passes every doctor check (or fail after --timeout seconds)."""
    deadline = time.monotonic() + args.timeout
    while True:
        exists = (run_dir(args.run) / "state.json").exists() if args.run else CURRENT.exists()
        try:
            state = load_state(args.run) if exists else None  # launch may not have started yet
        except json.JSONDecodeError:
            state = None  # caught a launch mid-write; read again next time round
        if state is not None and state["status"] == "running":
            if all(ok for _, ok, _ in doctor_checks(state)):
                print(f"READY run {state['run_id']} at {state['base_url']}")
                return
        if state is not None and state["status"] == "cleaned":
            sys.exit(f"Run {state['run_id']} was cleaned up (launch failed?). See its server.log.")
        if time.monotonic() > deadline:
            sys.exit("Not ready in time. Read the launch task's output and server.log, then run cleanup.")
        time.sleep(0.5)


def cmd_call(args) -> None:
    state = load_state(args.run)
    if state["status"] != "running":
        sys.exit(f"Run {state['run_id']} is {state['status']}; launch a new one.")
    if not args.path.startswith("/") or ":" in args.path:
        sys.exit(
            f"Path {args.path!r} is not a route like /students. Git Bash rewrites arguments that start with /"
            " into Windows paths: run the command as MSYS_NO_PATHCONV=1 .venv/Scripts/python.exe ..."
        )
    body = parse_fields(args.fields)
    status, response = http(args.method.upper(), state["base_url"] + args.path, body)
    label = args.label or f"{args.method} {args.path}"
    path = write_evidence(
        state,
        label,
        {
            "kind": "http",
            "label": label,
            "request": {"method": args.method.upper(), "path": args.path, "body": body},
            "response": {"status": status, "body": response},
        },
    )
    print(f"HTTP {status}")
    if response is None:
        print("(no body)")
    else:
        print(json.dumps(response, indent=2) if not isinstance(response, str) else response)
    print(f"evidence: {path}")


def cmd_db(args) -> None:
    state = load_state(args.run)
    with connect_to_schema(state["schema"], read_only=True) as conn:
        rows = conn.cursor(row_factory=dict_row).execute(args.query).fetchall()
    label = args.label or "db"
    path = write_evidence(state, label, {"kind": "db", "label": label, "query": args.query, "rows": rows})
    print(json.dumps(rows, indent=2, default=str))
    print(f"evidence: {path}")


def cmd_cleanup(args) -> None:
    state = load_state(args.run)
    started = own_pids(state)
    for pid in started:
        stop_process(pid)
    still_running = own_pids(state)
    if still_running:
        sys.exit(f"Could not stop pid(s) {still_running}; schema left in place.")
    schema = state["schema"]
    if not schema.startswith(SCHEMA_PREFIX):
        sys.exit(f"Refusing to drop schema {schema!r}: not a verification schema.")
    with get_connection() as conn:
        conn.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
    state["status"] = "cleaned"
    save_state(state)
    if CURRENT.exists() and CURRENT.read_text().strip() == state["run_id"]:
        CURRENT.unlink()
    evidence = sorted(Path(state["evidence_dir"]).iterdir())
    print(f"Stopped pid(s) {started}, dropped schema {schema}.")
    print(f"Evidence kept in {state['evidence_dir']} ({len(evidence)} files)")


def cmd_runs(args) -> None:
    if not ROOT.exists():
        print("No runs yet.")
        return
    current = CURRENT.read_text().strip() if CURRENT.exists() else None
    for path in sorted(ROOT.glob("*/state.json")):
        state = json.loads(path.read_text())
        alive = "alive" if own_pids(state) else "stopped"
        mark = "*" if state["run_id"] == current else " "
        print(f"{mark} {state['run_id']}  {state['status']:<9} {alive:<7} {state['base_url']}  {state['schema']}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    launch = sub.add_parser(
        "launch", help="create a fresh schema and serve on a free port; keeps running until cleanup"
    )
    launch.add_argument("--run-id", help="name for the run, e.g. swaps-1 (default: timestamp)")
    launch.set_defaults(func=cmd_launch)

    wait = sub.add_parser("wait", help="block until a run is ready")
    wait.add_argument("--run", help="run id (default: the current run)")
    wait.add_argument("--timeout", type=float, default=60)
    wait.set_defaults(func=cmd_wait)

    for name, func, text in (
        ("doctor", cmd_doctor, "read-only health check of a run"),
        ("cleanup", cmd_cleanup, "stop the run's server and drop its schema; evidence is kept"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("--run", help="run id (default: the current run)")
        p.set_defaults(func=func)

    call = sub.add_parser("call", help="send one HTTP request and record it")
    call.add_argument("method")
    call.add_argument("path", help="for example /students or /swap-requests/3/cancel")
    call.add_argument("fields", nargs="*", help="body fields: key=string or key:=json")
    call.add_argument("--label", help="evidence file name")
    call.add_argument("--run")
    call.set_defaults(func=cmd_call)

    db = sub.add_parser("db", help="run a read-only SQL query in the run's schema and record it")
    db.add_argument("query")
    db.add_argument("--label")
    db.add_argument("--run")
    db.set_defaults(func=cmd_db)

    sub.add_parser("runs", help="list runs and whether their servers are alive").set_defaults(func=cmd_runs)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
