# SeatSwap glossary

Domain terms with a precise meaning in this codebase. Use these names in code, docs and reviews.

**Registration ledger** (`ledger.py`): the only code that creates, moves or deletes registrations, writes their
meetings, or changes `seats_taken`. Every change keeps each offering's `seats_taken` equal to the number of registrations in it. It
knows nothing about HTTP or swap requests, so any booking system could use it. Its operations are `place`,
`remove` and `rotate`; it raises `LedgerError` subclasses for refusals a user can cause.

**Rotation**: a set of moves `(student, from_offering, to_offering)` carried out at once by `ledger.rotate`. It
must be *balanced*: each offering is given up exactly as often as it is taken, so no offering's `seats_taken`
changes and no seat is ever free for an outsider. Every swap cycle is a balanced rotation.

**Meeting**: one weekly class time, stored as a half-open range of minutes since Monday 00:00 (Mon 08:00-08:50 is
`[480, 530)`). A slot has its meetings in `slot_meetings` (A1 meets twice a week); a registration copies its
offering's meetings into `registration_meetings`.

**Clash**: two meetings of one student that overlap in time. The exclusion constraint on `registration_meetings`
makes a clash impossible; the ledger reports one as `ledger.Clash` (HTTP 409). Meetings that only touch (one ends at
08:50, the next starts at 08:50) don't clash.
