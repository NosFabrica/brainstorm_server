# app/routers/soundai_trial

A **trial**, staging only: an admin-only pass-through to GetSoundAI's OpenAI-compatible model server, so the
Observer's writer can be benchmarked against it ([story](../../../engineering-team/stories/soundai-trial/1-soundai-trial-route.md)).
Mounted only when `SOUNDAI_TRIAL_ENABLED`; never turned on in production.

| Route | What it does |
|---|---|
| `GET /admin/soundaiTrial/v1/models` | SoundAI's `/models`, status, body, `Content-Type` and `Retry-After` as it answers |
| `POST /admin/soundaiTrial/v1/chat/completions` | Checks SoundAI's rules first (422 naming the rule, nothing sent): `model` in `SOUNDAI_TRIAL_MODELS`, `user` 64 lowercase hex, `max_tokens` an integer 1..32,000, `messages` a non-empty list, no field twice, only `model`, `messages`, `user`, `max_tokens`, `stream`, `stream_options`, `temperature`, `top_p`, `stop`. Then forwards the body byte for byte with the deployment's key (never the caller's headers) and streams the answer back as it arrives |

- **Auth:** `verify_token` + `verify_admin_access`, included before `admin_router`.
- **One chat call at a time per process** (`Slot`): a second one is a 429 with `Retry-After: 30` and `X-Reason: soundai-trial-busy` (SoundAI's own 429 has no `X-Reason`). `_Relayed` closes the stream when the caller leaves (Starlette's `StreamingResponse` never closes its body), which frees the slot and SoundAI's connection; a slot held 15 minutes is taken as leaked, as a backstop.
- **SoundAI unreachable** (connect, no headers in 600 s, a non-2xx body that stalls, a body that won't decode): 502 with `X-Reason: soundai-unreachable`. Its own errors pass through.
- **The request's database session is closed before SoundAI is called**, so the sign-in check holds no connection through a long stream. Chat calls ask for an uncompressed answer (`Accept-Encoding: identity`), so no proxy holds tokens back.
- **Logs** carry the outcome, model, status and duration: never the key, a message or the `user` value.
- The client (`client.py`) is not closed in the lifespan, so the trial touches nothing outside this package.
- **No `app/services/` or `app/schemas/` module, on purpose**: the checks, the slot and the forwarding live in
  `router.py`, against the routers guide's layering, so the trial is one package to delete. A pass-through has no
  schema of its own (it answers SoundAI's shapes).
- **The `SOUNDAI_*` variables are not in `docker-compose.yml`, on purpose**: the trial runs only on staging, where
  brainstorm-k8s sets them (the key from a Secret). Locally, put them in `.env` (see `env.example`).

## Removing the trial

Delete this package and `tests/test_soundai_trial.py`; the `include_soundai_trial_router` import and call in
`app/routers/router.py`; the four `soundai_*` settings and their validator in `app/core/config.py`; the SoundAI
section of `env.example`; the row in `app/routers/CLAUDE.md`. No migration. Then drop the staging variables in
brainstorm-k8s.
