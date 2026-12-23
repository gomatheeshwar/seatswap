-- SeatSwap schema (PostgreSQL)
-- Goal: the database itself refuses to overbook a seat or double-register a student,
-- so correctness does not depend only on application code.

CREATE TABLE students (
    id        BIGSERIAL PRIMARY KEY,
    reg_no    TEXT NOT NULL UNIQUE,
    name      TEXT NOT NULL
);

CREATE TABLE courses (
    id        BIGSERIAL PRIMARY KEY,
    code      TEXT NOT NULL UNIQUE,
    title     TEXT NOT NULL,
    -- Set only on a lab course: the theory course it belongs to. A theory course has at most one lab course.
    theory_course_id BIGINT UNIQUE REFERENCES courses(id),
    UNIQUE (id, theory_course_id),                -- lets offerings check a lab's theory course
    CHECK (theory_course_id <> id)
);

-- One row per (course, faculty, slot) option a student can pick.
CREATE TABLE offerings (
    id           BIGSERIAL PRIMARY KEY,
    course_id    BIGINT NOT NULL REFERENCES courses(id),
    faculty_name TEXT NOT NULL,
    slot_code    TEXT NOT NULL,
    capacity     INT NOT NULL CHECK (capacity >= 0),
    seats_taken  INT NOT NULL DEFAULT 0,
    -- Set only on a lab: the theory class it goes with, and that class's course. The two foreign keys
    -- below share theory_course_id, so a lab can only be tied to a class of its own theory course.
    theory_course_id   BIGINT,
    theory_offering_id BIGINT,
    UNIQUE (course_id, faculty_name, slot_code),
    UNIQUE (id, course_id),                       -- lets registrations check offering belongs to course
    CHECK (seats_taken >= 0 AND seats_taken <= capacity),  -- never overbooked
    CHECK ((theory_course_id IS NULL) = (theory_offering_id IS NULL)),
    FOREIGN KEY (course_id, theory_course_id) REFERENCES courses (id, theory_course_id),
    FOREIGN KEY (theory_offering_id, theory_course_id) REFERENCES offerings (id, course_id)
);

-- A student holds at most one offering per course.
CREATE TABLE registrations (
    id           BIGSERIAL PRIMARY KEY,
    student_id   BIGINT NOT NULL REFERENCES students(id),
    course_id    BIGINT NOT NULL REFERENCES courses(id),
    offering_id  BIGINT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (student_id, course_id),
    FOREIGN KEY (offering_id, course_id) REFERENCES offerings(id, course_id)
);

CREATE TYPE swap_status AS ENUM ('pending', 'executed', 'cancelled', 'expired');

-- "I hold this unit and want that one", in any course. A unit is a theory class with one of its labs, or
-- a single offering with no lab. Multi-party swaps are cycles in the graph of these requests.
CREATE TABLE swap_requests (
    id               BIGSERIAL PRIMARY KEY,
    student_id       BIGINT NOT NULL REFERENCES students(id),
    from_offering_id     BIGINT NOT NULL REFERENCES offerings(id),
    from_lab_offering_id BIGINT REFERENCES offerings(id),
    to_offering_id       BIGINT NOT NULL REFERENCES offerings(id),
    to_lab_offering_id   BIGINT REFERENCES offerings(id),
    status           swap_status NOT NULL DEFAULT 'pending',
    idempotency_key  TEXT NOT NULL UNIQUE,        -- a retried request is never applied twice
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    -- IS DISTINCT FROM is <> that also works when a lab is null. Changing only the lab is a real trade.
    CHECK ((from_offering_id, from_lab_offering_id) IS DISTINCT FROM (to_offering_id, to_lab_offering_id))
);

CREATE INDEX idx_swap_pending ON swap_requests (status, from_offering_id, to_offering_id);
-- At most one pending request per student per unit they give up (from_offering_id says which unit, since a
-- student holds one offering per course). So two pending requests never give up the same seat.
-- Only pending rows count; executed, cancelled and expired requests don't block a new one.
CREATE UNIQUE INDEX uq_swap_one_pending ON swap_requests (student_id, from_offering_id)
    WHERE status = 'pending';
CREATE INDEX idx_registrations_offering ON registrations (offering_id);

-- Timetable: no student may hold two classes at the same time.
-- Times are minutes since Monday 00:00 as half-open ranges: Mon 08:00-08:50 is [480, 530).
-- btree_gist lets one exclusion constraint compare a plain column (student_id, with =) and a range (with &&).
-- It lives in public so dropping a test schema never drops it.
CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;

-- One row per weekly meeting of a timetable slot (A1, TA1, L31, ...). A slot means the same time for everyone.
-- The rows are data for one registration system: VIT's are in seeds/vit_timetable.sql.
CREATE TABLE slot_meetings (
    slot     TEXT NOT NULL,
    minutes  int4range NOT NULL CHECK (NOT isempty(minutes) AND minutes <@ int4range(0, 7 * 1440)),
    PRIMARY KEY (slot, minutes)
);

-- Lets registration_meetings check that a meeting's student is the registration's student.
ALTER TABLE registrations ADD UNIQUE (id, student_id);

-- The class times of each registration (its offering's slots), copied so the database can compare them.
-- The exclusion constraint refuses two overlapping rows for one student, even from two transactions
-- at once: the second insert waits for the first to commit, then fails.
CREATE TABLE registration_meetings (
    registration_id  BIGINT NOT NULL,
    student_id       BIGINT NOT NULL,
    minutes          int4range NOT NULL,
    FOREIGN KEY (registration_id, student_id) REFERENCES registrations (id, student_id) ON DELETE CASCADE,
    EXCLUDE USING gist (student_id WITH =, minutes WITH &&)
);
CREATE INDEX idx_registration_meetings_registration ON registration_meetings (registration_id);

-- Each offering's class times: its slot_code split at '+' ('A1+TA1' -> A1, TA1), joined to the timetable.
-- The one place that turns a slot_code into times, used whenever a registration's meetings are written or checked.
CREATE VIEW offering_meetings AS
SELECT o.id AS offering_id, m.minutes
FROM offerings o
JOIN slot_meetings m ON m.slot = ANY (string_to_array(o.slot_code, '+'));
