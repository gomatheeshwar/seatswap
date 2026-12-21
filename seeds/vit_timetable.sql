-- VIT FFCS timetable (from the author, 2026-12-20). Load after schema.sql.
-- Minutes since Monday 00:00, half-open: Mon 08:00-08:50 is [480, 530).

-- Theory slots: 50 minutes each.
INSERT INTO slot_meetings (slot, minutes)
SELECT slot,
       int4range(day_offset + extract(epoch FROM starts::time)::int / 60,
                 day_offset + extract(epoch FROM ends::time)::int / 60)
FROM (VALUES
    ('A1', 'Mon', '08:00', '08:50'), ('A1', 'Wed', '08:55', '09:45'),
    ('A2', 'Mon', '14:00', '14:50'), ('A2', 'Wed', '14:55', '15:45'),
    ('B1', 'Tue', '08:00', '08:50'), ('B1', 'Thu', '08:55', '09:45'),
    ('B2', 'Tue', '14:00', '14:50'), ('B2', 'Thu', '14:55', '15:45'),
    ('C1', 'Wed', '08:00', '08:50'), ('C1', 'Fri', '08:55', '09:45'),
    ('C2', 'Wed', '14:00', '14:50'), ('C2', 'Fri', '14:55', '15:45'),
    ('D1', 'Mon', '09:50', '10:40'), ('D1', 'Thu', '08:00', '08:50'),
    ('D2', 'Mon', '15:50', '16:40'), ('D2', 'Thu', '14:00', '14:50'),
    ('E1', 'Tue', '09:50', '10:40'), ('E1', 'Fri', '08:00', '08:50'),
    ('E2', 'Tue', '15:50', '16:40'), ('E2', 'Fri', '14:00', '14:50'),
    ('F1', 'Mon', '08:55', '09:45'), ('F1', 'Wed', '09:50', '10:40'),
    ('F2', 'Mon', '14:55', '15:45'), ('F2', 'Wed', '15:50', '16:40'),
    ('G1', 'Tue', '08:55', '09:45'), ('G1', 'Thu', '09:50', '10:40'),
    ('G2', 'Tue', '14:55', '15:45'), ('G2', 'Thu', '15:50', '16:40'),
    ('S1', 'Tue', '18:35', '19:25'), ('S2', 'Thu', '18:35', '19:25'),
    ('S3', 'Mon', '18:35', '19:25'), ('S4', 'Wed', '18:35', '19:25'),
    ('S11', 'Mon', '12:35', '13:25'), ('S15', 'Fri', '12:35', '13:25'),
    ('TA1', 'Fri', '09:50', '10:40'), ('TA2', 'Fri', '15:50', '16:40'),
    ('TAA1', 'Tue', '11:40', '12:30'), ('TAA2', 'Tue', '17:40', '18:30'),
    ('TB1', 'Mon', '10:45', '11:35'), ('TB2', 'Mon', '16:45', '17:35'),
    ('TBB1', 'Wed', '11:40', '12:30'), ('TBB2', 'Wed', '17:40', '18:30'),
    ('TC1', 'Tue', '10:45', '11:35'), ('TC2', 'Tue', '16:45', '17:35'),
    ('TCC1', 'Thu', '11:40', '12:30'), ('TCC2', 'Thu', '17:40', '18:30'),
    ('TD1', 'Wed', '10:45', '11:35'), ('TD2', 'Wed', '16:45', '17:35'),
    ('TDD1', 'Fri', '11:40', '12:30'), ('TDD2', 'Fri', '17:40', '18:30'),
    ('TE1', 'Thu', '10:45', '11:35'), ('TE2', 'Thu', '16:45', '17:35'),
    ('TF1', 'Fri', '10:45', '11:35'), ('TF2', 'Fri', '16:45', '17:35'),
    ('TG1', 'Mon', '11:40', '12:30'), ('TG2', 'Mon', '17:40', '18:30')
) AS theory (slot, day, starts, ends)
CROSS JOIN LATERAL (
    SELECT (array_position(ARRAY['Mon', 'Tue', 'Wed', 'Thu', 'Fri'], day) - 1) * 1440 AS day_offset
) AS d;

-- Lab slots: 50 minutes each, taken in pairs of 100 minutes (L1+L2 = Mon 08:00-09:40).
-- Each day has six morning labs and six afternoon labs, in three pairs each:
--   morning pairs start 08:00, 09:50, 11:40; afternoon pairs start 14:00, 15:50, 17:40 (110 minutes apart).
-- Mon has L1-L6 and L31-L36, Tue L7-L12 and L37-L42, ... Fri L25-L30 and L55-L60.
-- The odd lab of a pair is its first 50 minutes, the even lab its second 50.
INSERT INTO slot_meetings (slot, minutes)
SELECT 'L' || (half * 30 + day * 6 + n),
       int4range(start, start + 50)
FROM generate_series(0, 4) AS day,          -- Mon = 0 .. Fri = 4
     generate_series(0, 1) AS half,         -- 0 = morning (08:00), 1 = afternoon (14:00)
     generate_series(1, 6) AS n,            -- position of the lab within that half-day
     LATERAL (SELECT day * 1440 + (480 + half * 360) + (n - 1) / 2 * 110 + (n - 1) % 2 * 50 AS start) AS s;
