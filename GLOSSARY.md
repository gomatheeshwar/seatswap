# SeatSwap glossary

Domain terms with a precise meaning in this codebase. Use these names in code, docs and reviews.

**Registration ledger** (`ledger.py`): the only code that creates, moves or deletes registrations, writes their
meetings, or changes `seats_taken`. Every change keeps each offering's `seats_taken` equal to the number of registrations in it. It
knows nothing about HTTP or swap requests, so any booking system could use it. Its operations are `place`,
`remove` and `rotate`; it raises `LedgerError` subclasses for refusals a user can cause.

**Trading** (`trading.py`): the only code that writes `swap_requests`. Its operations are `ask`, `read`, `cancel` and
`cancel_for_dropped_unit`. It knows nothing about HTTP; it raises `TradeError` subclasses for refusals a user can cause.

**Unit**: the offerings a student takes, gives up or trades as one thing, written as a tuple of offering ids:
`(theory, lab)`, or `(offering,)` for a one-part course or a repeater. Two units are the same only if every part is.
The ledger does all of a unit or none of it, and doesn't know what theory and lab are.

**Repeater**: a student who passed one part of a theory+lab course and failed the other. They hold only the failed part,
and trade it only with another repeater of that part. SeatSwap trusts the caller's `repeating: true`.

**Circle** (or cycle): pending requests where each student's wanted unit is the one the next student gives up, back to the
first. At most 5 students, each at most once.

**Rotation**: a set of moves `(student, from_unit, to_unit)` carried out at once by `ledger.rotate`. It must be
*balanced*: each single offering is given up exactly as often as it is taken, so no offering's `seats_taken`
changes and no seat is ever free for an outsider. Every swap cycle is a balanced rotation.

**Trade lock** (`ledger.lock_trades`): the one lock of the whole system that keeps trades apart. Creating or
cancelling a trade request takes it *exclusive* (one at a time); a drop takes it *shared* (drops run side by side, but
never during a trade); registering doesn't take it. It is a PostgreSQL advisory lock, held until the transaction ends,
and it always comes first: trade lock, offerings, students, registrations.

**Meeting**: one weekly class time, stored as a half-open range of minutes since Monday 00:00 (Mon 08:00-08:50 is
`[480, 530)`). A slot has its meetings in `slot_meetings` (A1 meets twice a week); a registration copies its
offering's meetings into `registration_meetings`.

**Clash**: two meetings of one student that overlap in time. The exclusion constraint on `registration_meetings`
makes a clash impossible; the ledger reports one as `ledger.Clash` (HTTP 409). Meetings that only touch (one ends at
08:50, the next starts at 08:50) don't clash.
