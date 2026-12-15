# Process record: Story 1 — A metered gateway to SoundAI

Kept outside the story so the interior gates' judges, who read the story, never see other gates' outcomes or
progress (light-profile.md, Interior gates). Read at Gate B.

- J1 kicked back twice: round 1 for the blast radius (`tests/test_scheduling_crud.py` unnamed); round 2 because both
  artifacts were edited while it judged them and its prompt named files already being changed (blinding broken), plus
  two content gaps (no Policy resolving; the Observer's two refused requests per retry). J2 kicked back twice: round 1
  for the undecodable-answer and read-path error paths; round 2 because its database-down tests faked the outage with
  an exception the stack doesn't raise. Two consecutive kick-backs on each paged the operator, per the profile.
- **Deviation:** implementation began while J1 and J2 were still out (settings, models, the migration, the repo and
  services were drafted during round 1), against the profile's order. Recorded here for Gate B.
- J1 round 3 approved every item on its merits but voided its own verdict: the story it was handed still carried
  this record (blinding broken). The record moved here; J1 re-spawned on the story without it.
- J2 round 3 kicked back on two error paths: PostgreSQL down at settlement (U9e) named no exception, and a 2xx
  non-streamed body that isn't a JSON object had no stated outcome. Both fixed in the plan.
- J1 round 4 (story without this record): APPROVE.
- J2 round 4 kicked back on AC8's "won't decode" for a 2xx non-streamed body, and the model list's: both now have
  handles, and the router reads a non-streamed 2xx whole so a body that won't decode is a 502 (it had been relayed
  as a stream, which would have sent a 200 cut short). Its notes also put every new test file in the story's blast
  radius (a story change, so J1 judged it again) and moved U11 to `tests/test_scheduling_crud.py`, as the story says.
- While writing the tests: a limit of 0 granted grace to a reader with a recent `under_limit` row (a Policy lowered
  to 0 mid-print); fixed in `admission_decision`, as AC6 says ("a limit of 0 refuses every call"). Found also, not
  this story's: `execute_db_statement`'s error log passes an argument its message has no slot for (OPEN.md).
- Operator answered the J2 page once more: re-judge and continue; on another kick-back, fix and re-judge without
  paging unless it's a design change.
- J1 round 5 and J2 round 5: APPROVE (both blinded). J3: APPROVE; its one note (a duplicate, vacuous
  `test_admission_decision` case) was removed before the commit.
- Mutation spot-check by the implementer, in a scratch copy: eight critical lines broken one at a time (a prefix
  caller key, grace at a limit of 0, the reservation not committed, the slot kept on a quota refusal, a second
  settle overwriting, malformed `usage` trusted, a cut-short stream not marked, `OSError` not mapped to 503); each
  failed a test.
- Gate B (independent reviewer): PASS with should-fix, four should-fixes and six notes. All four should-fixes and
  notes 2–6 fixed after the first commit; note 1 is an OPEN.md row. Fixing should-fix 1 turned up a bug in the admin
  read (`model_dump()` re-parsed the `Z` as an aware time), also fixed. See the review's Response.
- Audit after Gate B (an independent agent, 2026-12-15): two low bugs, both fixed.
  - Admission read `used` and the reset's rows in two statements, so a settlement committed between them could
    refuse a capped reader with the limit-0 message and no `Retry-After` (reproduced on PostgreSQL). `admit` now reads
    the window once, picks the message from the limit, and reads nothing for a limit of 0 or none. The same
    interleaving now admits the reader. The reset in the 429's detail is now said to the second, rounded up.
  - The 15-minute slot reclaim could take a live call's slot: nothing bounded a whole call. A call now has 30
    minutes, checked at each wait on SoundAI, and the reclaim is 35. Each of the three deadline sites, removed,
    hangs its test.
  - Its performance notes (settling before the answer ends, the body read whole, the stream meter's buffer, the
    round trips at admission, no upper bound on the window) were not acted on here.
