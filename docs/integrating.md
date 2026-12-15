# Integrating with Brainstorm

For Nostr clients that offer Brainstorm trust scores to their users. There is no registration and no API key: any app can call the API on behalf of a user who signs in with their own Nostr key.

Base URL: `https://api.brainstorm.world` (staging: `https://brainstormserver-staging.nosfabrica.com`).

## 1. Sign the user in

Follow [authentication.md](authentication.md). In short:

1. `GET /authChallenge/{pubkey}` returns `{"data": {"challenge": "<hex>"}}`.
2. The user signs a kind 22242 event with empty content and the tags below.
3. `POST /authChallenge/{pubkey}/verify` with `{"signed_event": <event>}` returns `{"data": {"token": "<jwt>"}}`.
4. Send `Authorization: Bearer <jwt>` on the calls below.

The first sign-in creates the user's Brainstorm account.

## 2. Identify your app (optional, please)

Add the [NIP-89](https://github.com/nostr-protocol/nips/blob/master/89.md) `client` tag your app already puts on the events it publishes:

```json
[
  ["t", "brainstorm_login"],
  ["challenge", "<challenge>"],
  ["client", "Amethyst"]
]
```

We store the name as you send it, so send the same one every time.

The tag is not a permission and changes nothing about access or rate limits. Leaving it out works the same. We use it only to count how many users each app brings and keeps active.

Without the tag, we fall back to the request's `Origin` header, which only browsers send. A native app without the tag is counted as unknown.

## 3. Get the user scored

1. `POST /user/graperank` queues a score run. `409` with `detail.code` `FOLLOWS_NOT_READY` means the user's follow list hasn't reached us yet, `403` that a run was requested too recently, and `429` that the user's run quota is used up (`detail` says when it resets).
2. `GET /user/history` returns `ta_pubkey`, the key that signs the user's kind 30382 scores, and `last_time_calculated_graperank`, which is null until the first run finishes.
3. `GET /setup/{pubkey}` (no auth) returns the kind 10040 rows that point at Brainstorm. Publish them in the user's own kind 10040.

Scores are published to `wss://scores.brainstorm.world`.

## Limits and errors

- Auth failures: `401` with a `detail` message. Sign in again.
- Rate limits: `429`. Per-IP limits carry `Retry-After`; the run quota's `429` doesn't.
- CORS allows any origin, and no cookies are used.
