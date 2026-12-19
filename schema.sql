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
    title     TEXT NOT NULL
);

-- One row per (course, faculty, slot) option a student can pick.
CREATE TABLE offerings (
    id           BIGSERIAL PRIMARY KEY,
    course_id    BIGINT NOT NULL REFERENCES courses(id),
    faculty_name TEXT NOT NULL,
    slot_code    TEXT NOT NULL,
    capacity     INT NOT NULL CHECK (capacity >= 0),
    seats_taken  INT NOT NULL DEFAULT 0,
    UNIQUE (course_id, faculty_name, slot_code),
    UNIQUE (id, course_id),                       -- lets registrations check offering belongs to course
    CHECK (seats_taken >= 0 AND seats_taken <= capacity)   -- never overbooked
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

-- "I hold from_offering and want to_offering (same course)."
-- Multi-party swaps are found later as cycles in the graph of these requests.
CREATE TABLE swap_requests (
    id               BIGSERIAL PRIMARY KEY,
    student_id       BIGINT NOT NULL REFERENCES students(id),
    from_offering_id BIGINT NOT NULL REFERENCES offerings(id),
    to_offering_id   BIGINT NOT NULL REFERENCES offerings(id),
    status           swap_status NOT NULL DEFAULT 'pending',
    idempotency_key  TEXT NOT NULL UNIQUE,        -- a retried request is never applied twice
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (from_offering_id <> to_offering_id)
);

CREATE INDEX idx_swap_pending ON swap_requests (status, from_offering_id, to_offering_id);
-- At most one pending request per student per offering they give up. A student holds one offering per
-- course, so this means one pending swap per course: two pending requests can never both execute.
-- Only pending rows count; executed, cancelled and expired requests don't block a new one.
CREATE UNIQUE INDEX uq_swap_one_pending ON swap_requests (student_id, from_offering_id)
    WHERE status = 'pending';
CREATE INDEX idx_registrations_offering ON registrations (offering_id);
