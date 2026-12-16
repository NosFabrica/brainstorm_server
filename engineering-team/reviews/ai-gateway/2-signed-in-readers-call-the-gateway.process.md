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
- Operator answered the J1 page: "Re-judge and continue" (to the question: re-judge and go on to the code, fixing
  small kick-backs without paging unless the design itself must change). J1 and J2 re-spawned (J2 because two
  handles were reworded after its approval).
- J1 round 3 kicked back: a NIP-98 sign-in reads the whole body (`nip98.py`) before the cap could, so the cap
  bounded nothing for it. Fixed: the cap is read in `verify_reader_session` before the session check, the bytes kept
  on the request; a too-large body is a 413 before a 401 (D4, D6). J2 round 3 kicked back: Redis at sign-in neither
  tested nor listed; R7b tested only `ConnectionError`. Fixed: R2f, R7b over both, plus R4b and R8e (its notes).
  Per the operator's answer, fixed and re-judged without paging: the order of refusals is the one design change,
  inside the design. Both judges again saw from `git log` that earlier rounds ran; both say it didn't bear.
- J2 round 4: APPROVE. J1 round 4 kicked back on the blast radius alone: `app/routers/router.py` (its comment on
  the gateway's mounts, and its include order D1 rests on) and the `ai_usage.caller` column comment. Both named as
  changed (comments only). Its note on the legacy `access_token` header: `verify_reader_session` takes it through
  `Security(auth_jwt_header)` and passes it on.
- J1 round 5: APPROVE on all five items, but void: the judge read `git log` itself and saw the earlier rounds
  (blinding broken by the judge, not the prompt). Re-spawned as round 6 with the one added line "do not read git
  history"; no artifact changed between 5 and 6.
- J1 round 6: APPROVE, blinding intact (no git history, no reviews folder read). J1 and J2 both stand approved;
  implementation starts.
- Implementation: gate green (black, isort, flake8, mypy exit 0; 3249 passed, 269 integration deselected, the
  repo's recorded deviation). Mutation spot-check, 12 mutants over the new rules (the not-you check, the readers'
  share, the per-reader cap, the tool-call estimate, the `reader` name, the digest bucket, the cap before sign-in,
  the store error to 503, the tools type check, `allow_nan`, the rate check, the readers switch): all 12 killed.
  While moving the drafts in, two test-draft bugs were fixed (the slot-share test expected "busy" with a slot free;
  the sign-in override skipped the cap, so `keep_capped_body` was split out and the override runs it).
- J3 round 1: APPROVE on all four items, but void: the prompt said to read the commit's diff and also not to read
  `engineering-team/reviews/`, and the diff holds this file; the judge read its hunk. Its one observation, kept:
  R14 signed in through the override, so its "never the token" check could not fail. R14 now signs in with a real
  token through `verify_reader_session`; a mutant logging the Authorization header is killed. Re-spawned as round 2
  with the reviews folder excluded from the diff's pathspec.
- End to end on the local stack (Brainstorm-UI's `e2e:local`: real Postgres and Redis, this branch's server, a
  fake SoundAI over TLS that answers with a usage block): a real `/authChallenge` login, then `/user/ai/v1/models`
  401 unsigned and 200 signed in (from settings); chat with no `user` 200, `user` someone else's 422, `user` the
  reader's own 200, with `tools` and `tool_choice` 200; 3 MiB unsigned 413; the session token on `/ai/v1` 401; a
  NIP-98 streamed call 200 with `[DONE]`; the sixth counted call in a minute (limit 5) 429 `ai-reader-rate`,
  `Retry-After: 60`. `ai_usage` holds five rows, caller `reader`, the reader's pubkey, 300/500 tokens; `/user/aiUsage`
  says 4,000 used. The server log names `caller=reader` and the rate bucket by digest; the pubkey appears only on
  the login lines, which predate this story; no token appears.
- J3 round 2: APPROVE, blinding intact, bound to `eba1020` (re-run on an exact export; 3249 passed; eight more
  mutants of its own, all killed). Non-blocking: R14 patches loggers rather than caplog; R12's preflight is sent
  to the chat path only; R8d's mid-stream case calls `forward_chat` directly. Gate B next.
- Gate B (independent reviewer, blinded from this record and the commit messages): PASS with should-fix, nothing
  blocking; two should-fix, seven notes, two harness frictions. Both should-fix fixed (the grace window: ADR 0002
  D9, AC15, R15; the bucket's exact digest), notes 1, 2, 3, 7 fixed, 5 and 6 recorded in OPEN.md, 4 accepted with
  a reason. Five mutants of the fixes, all killed. Gate: 3251 passed. D9 changes `ai_quota.py` and
  `ai_usage_repo.py`, which the story had as affected but not edited: the blast radius now names them. Awaiting the
  human Gate B verdict.
- Gate B: the human accepted the verdict (PASS, should-fix answered) on 2026-12-15. Story 2's server side is done;
  the Brainstorm-UI half follows in its own repo.
- Audit fixes, 2026-12-15 (an audit of both stories' server code; each fix has a test that fails before it and
  passes after):
  - The call's deadline now covers a stream's sends too: `_Relayed` holds the whole response inside
    `CALL_DEADLINE_SECONDS`, so a caller that stops reading is cut off and the call settles `dropped` and frees its
    slot by the deadline, not at the 35-minute reclaim (`test_a_caller_that_stops_reading_is_cut_off_at_the_deadline`,
    ASGI 2.3 and 2.4).
  - `_enforce_window`: a counter refused with no expiry (its first `EXPIRE` lost) gets one then, so it can't lock
    its bucket out for good (`test_a_counter_whose_expiry_never_landed_gets_one_when_it_refuses`). OPEN.md's row
    closed.
  - `/ai/v1/chat/completions`: a client gone before its body is whole is a quiet 400, as on the reader route, through
    one helper (`router.whole_body`) (`test_a_client_gone_mid_body_is_a_quiet_400`).
  - A Policy's `ai_token_limit` and `ai_token_window_seconds` past INTEGER are a 422, not a 500 at the write
    (`test_a_new_policy_past_integer_is_a_422`, two new cases of `test_patch_null_window_is_a_422`).
  - `StreamMeter.feed` is linear: only the new chunk is searched for line ends, and a line past 1 MiB is counted
    as text, never held (`test_a_stream_of_one_endless_line_is_read_in_linear_time`,
    `test_a_line_at_the_bound_is_still_parsed`).
  - Grace: behaviour kept; ADR 0001 no longer says "at most one print's worth" (the bound is what one caller sends
    within the grace window of its last `under_limit` admission), and the settings comment no longer says "the
    same reader's calls". ADR 0002 D9 points at the correction.
  - Refactors, no behaviour change: one 503 for usage that can't be read or checked (`usage.unavailable()` and
    `unavailable_response()`, one wording, the reader route's and the chat route's copies gone); `ai_quota.STORE_ERRORS`
    exported and used by the reader route; one pubkey regex (`app/utils/nostr.HEX64_PUBKEY`); the unread body's
    estimate computed once in `_answer_whole`; the streaming half of `forward_chat` is `_Stream`; the unused
    `used_tokens_since_on_db` deleted, its integration checks now sum `counted_rows_since_on_db`.
  - Gate green (fmt, imports, lint, types exit 0; 3261 passed, 269 integration deselected). The integration suite
    was not run: no Postgres or Docker daemon in this container; the edited file collects (8 tests).
