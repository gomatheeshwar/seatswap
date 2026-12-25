# Week 4: load tests, README and measured numbers

Approved by the author on 2026-12-25, including the Locust 2.48.0 dependency.

## Intent and the why

Students who trade seats by hand lose them to others who keep refreshing. SeatSwap claims that can't happen during a
trade. Week 4 turns the claim into numbers, for the resume and for the pitch to VIT's Software Development Cell.

## Goals

1. **Sniper test.** The same snipers attack the same full classes in two ways:
   - *WhatsApp way* (the control): both students drop, pause, then each registers for the other's class. The pause is
     our assumption, so 0, 1 and 5 seconds are all tested and reported.
   - *SeatSwap*: both students send a trade request.

   Count trades completed, seats lost by the traders, and seats gained by snipers.
2. **Speed test.** Trades per second under the one trade lock, and response times (median, 95th and 99th percentile),
   with few and with many requests already pending.
3. **Do waiting trades hold up registers?** Registers don't take the trade lock, but they share the server's worker
   threads (about 40 by default) with trades that wait for it. Measure register times with and without trade traffic.
4. **Docs.** README with the story, a diagram, the results and their limits. `docs/HOW_IT_WORKS.md` gets the measured
   numbers, and a correction if goal 3 shows that registers do wait.

## Non-goals and anti-goals

- No performance fix before a number shows the need, and none without the author's OK.
- No "sniper-proof" claim from a run where the snipers had no real chance: the control must show them succeeding.
- No frontend, Redis or notifications.

## Constraints

- Everything runs in a throwaway schema on its own port, never in the dev data (`public`).
- After every run, check that seat counts match registrations, nothing is overbooked, nobody has a clash and no request
  got a 500.
- PostgreSQL allows 100 connections, and the server opens one per request: stay below that.
- Server, database and Locust share one laptop. The README says so beside the numbers.
- Each run takes about a minute at most, and runs that measure speed are never run side by side.
- Locust is listed in `loadtest/requirements.txt`, so the app doesn't need it.

## Approaches

- **Control and SeatSwap under the same attack, with Locust. Chosen by the author.** The control proves the attack works.
- SeatSwap only: less work, but a 0 with nothing to compare it with proves little.
- A hand-written script: full control over timing, but Locust is already in the stack and measures response times for us.

## Left to the builder

Number of traders and snipers, how often snipers retry, the pending-queue sizes, and the file layout in `loadtest/`.
