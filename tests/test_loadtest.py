"""The load test's own bookkeeping: a wrong check there would make every measured number worthless."""

import sys
from pathlib import Path

import pytest

import ledger

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "loadtest"))
import world as worlds  # noqa: E402


@pytest.fixture
def small(db):
    return worlds.sniper_world(db, pairs=2, snipers_per_class=1, fillers=1)


def test_a_new_world_is_full_and_breaks_no_rule(db, small):
    assert db.execute("SELECT count(*) FROM offerings WHERE seats_taken < capacity").fetchone()[0] == 0
    assert worlds.broken_rules(db) == []
    assert worlds.sniper_result(db, small) == {"pairs": 2, "traded": 0, "without_seat": 0, "sniped": 0}


def test_a_wrong_seat_count_is_reported(db, small):
    db.execute("UPDATE offerings SET seats_taken = 0 WHERE id = %s", (small["pairs"][0][0]["holds"],))
    assert worlds.broken_rules(db) == ["a class's seats_taken differs from its registrations"]


def test_a_clash_is_reported(db, small):
    a, _ = small["pairs"][0]
    c, _ = small["pairs"][1]  # another course at the same time as a's
    db.execute("DELETE FROM registration_meetings")  # so the database can't refuse the clash itself
    db.execute("ALTER TABLE registration_meetings DROP CONSTRAINT registration_meetings_student_id_minutes_excl")
    db.execute("UPDATE offerings SET capacity = capacity + 1 WHERE id = %s", (c["holds"],))
    ledger.place(db, a["student"], (c["holds"],))
    assert worlds.broken_rules(db) == ["a student has two classes at the same time"]


def test_the_result_counts_trades_lost_seats_and_sniped_seats(db, small):
    (a, b), (c, d) = small["pairs"]
    ledger.rotate(
        db, [(a["student"], (a["holds"],), (b["holds"],)), (b["student"], (b["holds"],), (a["holds"],))]
    )
    ledger.remove(db, [c["registration"]])
    sniper = next(s for s in small["snipers"] if s["wants"] == c["holds"])
    ledger.place(db, sniper["student"], (c["holds"],))
    assert worlds.sniper_result(db, small) == {"pairs": 2, "traded": 1, "without_seat": 1, "sniped": 1}


def test_a_speed_world_breaks_no_rule(db):
    made = worlds.speed_world(db, pairs=2, pending=3, newcomers=4)
    assert worlds.broken_rules(db) == []
    assert len(made["newcomers"]) == 4
    assert db.execute("SELECT count(*) FROM swap_requests WHERE status = 'pending'").fetchone()[0] == 3
