# Process record: Story 2 — Signed-in readers call the AI gateway

Kept outside the story so the interior gates' judges, who read the story, never see other gates' outcomes or
progress (light-profile.md, Interior gates). Read at Gate B.

- Baseline before work began: `poe check_all` with integration tests deselected, green (3,166 passed, 269
  deselected). Run through `poetry run poe …`; plain `poe` isn't on this machine's PATH.
- The design documents were committed (41510a5) while J1 and J2 round 1 judged them, at a stop hook's request; the
  files weren't changed while they judged.
- A first draft of `reader.py` was written in the session's scratch directory while round 1 judged, outside the repo.
- J1 round 1 kicked back: a reader's `user` couldn't be left out with the shared rules as they stood; the edge case
  "`/user/ai` alone is a 404" was false (the public lookup answers any one-segment path); `verify_token`'s
  request-scoped `get_db` session would be held through a reader's whole call; the blast radius missed
  `app/services/CLAUDE.md`, `auth.py` and the public `/{pubkey}` route; the trigger list missed request routing.
  All fixed: `checked(..., user_required=False)`, the edge case dropped, `verify_reader_session` on its own short
  session, the files named, the trigger listed.
- J2 round 1 kicked back on one error path: the store `verify_token` reads failing at sign-in. Now R2d (a 503) and
  R2e (the session closed before admission); NIP-98's success and unregistered paths are listed as not covered,
  with the reason.
- J2 round 2: APPROVE. Its judge read `git log` itself and saw from a commit subject that this was a later round;
  it says its verdict didn't depend on that.
- J1 round 2 kicked back: the rate limiter logs bucket keys, so keying the bucket by pubkey broke AC14; the blast
  radius missed `tests/test_ai_usage_reads.py`; two more triggers (values in more than one repo, a wire format) went
  unnamed. Fixed: the bucket is a digest of the pubkey, AC14 says what `verify_token` still logs, the file is named,
  the triggers listed. Two consecutive kick-backs on J1: the operator is paged, per the profile.
