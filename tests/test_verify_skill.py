"""The verify skill's cleanup may stop only the processes its own run started."""

import argparse
import importlib.util
import json
import subprocess
import sys

import pytest

from db import REPO


@pytest.fixture
def verify(tmp_path, monkeypatch):
    path = REPO / ".claude" / "skills" / "verify-seatswap" / "verify.py"
    spec = importlib.util.spec_from_file_location("verify_skill", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    monkeypatch.setattr(module, "CURRENT", tmp_path / "current")
    return module


@pytest.fixture
def process():
    """A harmless program that is running when cleanup starts."""
    with subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) as process:
        yield process
        process.kill()


def clean_up(verify, **pids):
    """Run cleanup for a run with these saved process details. (Its schema never existed.)"""
    folder = verify.run_dir("test")
    (folder / "evidence").mkdir(parents=True)
    state = {"run_id": "test", "schema": "seatswap_verify_never_created",
             "evidence_dir": str(folder / "evidence"), "status": "running", **pids}
    (folder / "state.json").write_text(json.dumps(state))
    verify.cmd_cleanup(argparse.Namespace(run="test"))


def test_cleanup_spares_a_program_that_reused_the_pid(verify, process):
    clean_up(verify, pid=process.pid, pid_started="long before this program started")

    assert process.poll() is None


def test_cleanup_stops_the_process_the_run_started(verify, process):
    clean_up(verify, pid=process.pid, pid_started=verify.process_started(process.pid))

    process.wait(timeout=10)
