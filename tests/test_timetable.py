"""The timetable: slot_meetings (seeded from VIT's timetable) and registration_meetings.

Times are minutes since Monday 00:00, as half-open ranges: Mon 08:00-08:50 is [480, 530).
"""

import psycopg
import pytest

MON, TUE, WED, THU, FRI = (day * 1440 for day in range(5))


def at(day, hhmm):
    """Minutes since Monday 00:00 for a day offset and an 'HH:MM' time."""
    hours, minutes = hhmm.split(":")
    return day + int(hours) * 60 + int(minutes)


def meetings(db, slot):
    """A slot's weekly meetings as (start, end) pairs, earliest first."""
    rows = db.execute(
        "SELECT lower(minutes), upper(minutes) FROM slot_meetings WHERE slot = %s ORDER BY minutes",
        (slot,),
    ).fetchall()
    return [tuple(row) for row in rows]


def overlap(db, slots_a, slots_b):
    """True if any meeting of slots_a overlaps any meeting of slots_b."""
    return db.execute(
        """
        SELECT EXISTS (
            SELECT FROM slot_meetings a JOIN slot_meetings b ON a.minutes && b.minutes
            WHERE a.slot = ANY (%s) AND b.slot = ANY (%s)
        )
        """,
        (slots_a, slots_b),
    ).fetchone()[0]


# ---------- the seed ----------


def test_a1_meets_monday_and_wednesday(db):
    assert meetings(db, "A1") == [(at(MON, "08:00"), at(MON, "08:50")), (at(WED, "08:55"), at(WED, "09:45"))]


def test_lab_pair_l1_l2_covers_monday_08_00_to_09_40(db):
    assert meetings(db, "L1") == [(at(MON, "08:00"), at(MON, "08:50"))]
    assert meetings(db, "L2") == [(at(MON, "08:50"), at(MON, "09:40"))]


def test_last_lab_of_the_week_is_friday_evening(db):
    assert meetings(db, "L60") == [(at(FRI, "18:30"), at(FRI, "19:20"))]


def test_every_lab_slot_meets_once_for_50_minutes(db):
    labs = db.execute(
        """
        SELECT slot, count(*), min(upper(minutes) - lower(minutes)), max(upper(minutes) - lower(minutes))
        FROM slot_meetings WHERE slot LIKE 'L%%' GROUP BY slot
        """
    ).fetchall()
    assert sorted(slot for slot, *_ in labs) == sorted(f"L{n}" for n in range(1, 61))
    assert {(count, shortest, longest) for _, count, shortest, longest in labs} == {(1, 50, 50)}


def test_no_two_theory_slots_overlap(db):
    # True of VIT's grid, so it catches most typos in the theory rows of the seed.
    clashes = db.execute(
        """
        SELECT a.slot, b.slot FROM slot_meetings a
        JOIN slot_meetings b ON a.slot < b.slot AND a.minutes && b.minutes
        WHERE a.slot NOT LIKE 'L%%' AND b.slot NOT LIKE 'L%%'
        """
    ).fetchall()
    assert clashes == []


def test_a1_overlaps_lab_pair_l1_l2(db):
    assert overlap(db, ["A1"], ["L1", "L2"])


def test_a1_and_f1_do_not_overlap(db):
    assert not overlap(db, ["A1"], ["F1"])


def test_s11_overlaps_lab_pair_l5_l6(db):
    assert overlap(db, ["S11"], ["L5", "L6"])


# ---------- registration_meetings ----------


def add_registration(db, student_id, code):
    """A course, an offering and the student's registration in it, inserted directly. Returns its id."""
    course = db.execute(
        "INSERT INTO courses (code, title) VALUES (%s, %s) RETURNING id", (code, code)
    ).fetchone()[0]
    offering = db.execute(
        """
        INSERT INTO offerings (course_id, faculty_name, slot_code, capacity)
        VALUES (%s, 'Dr. Rao', 'A1', 10) RETURNING id
        """,
        (course,),
    ).fetchone()[0]
    return db.execute(
        "INSERT INTO registrations (student_id, course_id, offering_id) VALUES (%s, %s, %s) RETURNING id",
        (student_id, course, offering),
    ).fetchone()[0]


def add_meeting(db, registration_id, student_id, start, end):
    db.execute(
        "INSERT INTO registration_meetings (registration_id, student_id, minutes) VALUES (%s, %s, int4range(%s, %s))",
        (registration_id, student_id, start, end),
    )


def test_a_student_cannot_hold_two_overlapping_meetings(db, student_id):
    first = add_registration(db, student_id, "CS101")
    second = add_registration(db, student_id, "MA101")
    add_meeting(db, first, student_id, 480, 530)
    with pytest.raises(psycopg.errors.ExclusionViolation), db.transaction():
        add_meeting(db, second, student_id, 500, 550)


def test_back_to_back_meetings_do_not_clash(db, student_id):
    first = add_registration(db, student_id, "CS101")
    second = add_registration(db, student_id, "MA101")
    add_meeting(db, first, student_id, 480, 530)
    add_meeting(db, second, student_id, 530, 580)  # half-open: 530 is not inside [480, 530)


def test_two_students_can_meet_at_the_same_time(db, student_id):
    other = db.execute("INSERT INTO students (reg_no, name) VALUES ('TEST002', 'Ravi') RETURNING id").fetchone()[0]
    add_meeting(db, add_registration(db, student_id, "CS101"), student_id, 480, 530)
    add_meeting(db, add_registration(db, other, "MA101"), other, 480, 530)


def test_meeting_student_must_match_the_registration(db, student_id):
    other = db.execute("INSERT INTO students (reg_no, name) VALUES ('TEST002', 'Ravi') RETURNING id").fetchone()[0]
    registration = add_registration(db, student_id, "CS101")
    with pytest.raises(psycopg.errors.ForeignKeyViolation), db.transaction():
        add_meeting(db, registration, other, 480, 530)


def test_deleting_a_registration_deletes_its_meetings(db, student_id):
    registration = add_registration(db, student_id, "CS101")
    add_meeting(db, registration, student_id, 480, 530)
    db.execute("DELETE FROM registrations WHERE id = %s", (registration,))
    assert db.execute("SELECT count(*) FROM registration_meetings").fetchone()[0] == 0
