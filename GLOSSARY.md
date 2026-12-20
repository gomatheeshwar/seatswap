# SeatSwap glossary

Domain terms with a precise meaning in this codebase. Use these names in code, docs and reviews.

**Registration ledger** (`ledger.py`): the only code that creates, moves or deletes registrations or changes
`seats_taken`. Every change keeps each offering's `seats_taken` equal to the number of registrations in it. It
knows nothing about HTTP or swap requests, so any booking system could use it. Its operations are `place`,
`remove` and `rotate`; it raises `LedgerError` subclasses for refusals a user can cause.

**Rotation**: a set of moves `(student, from_offering, to_offering)` carried out at once by `ledger.rotate`. It
must be *balanced*: each offering is given up exactly as often as it is taken, so no offering's `seats_taken`
changes and no seat is ever free for an outsider. Every swap cycle is a balanced rotation.
