import re
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_CALLER_NAME = re.compile(r"[a-z0-9-]{1,32}")
_CALLER_KEY = re.compile(r"[!-~]{32,256}")
# The ledger's caller for a signed-in reader's own calls (ADR ai-gateway/0002
# D2): no service may take the name.
READER_CALLER = "reader"


def parse_caller_keys(raw: str) -> list[tuple[str, str]]:
    """AI_GATEWAY_CALLER_KEYS as (name, key) pairs, or a ValueError naming the
    variable and the rule, never a key (ADR ai-gateway/0001 D2)."""
    pairs: list[tuple[str, str]] = []
    for entry in (part.strip() for part in raw.split(",")):
        if not entry:
            continue
        name, colon, key = entry.partition(":")
        if not colon or not _CALLER_NAME.fullmatch(name):
            raise ValueError(
                "AI_GATEWAY_CALLER_KEYS entries are name:key, the name 1-32 of a-z0-9-"
            )
        if name == READER_CALLER:
            raise ValueError(
                "AI_GATEWAY_CALLER_KEYS must not name a caller 'reader': "
                "it is the signed-in readers' own"
            )
        if not _CALLER_KEY.fullmatch(key) or ":" in key:
            raise ValueError(
                "AI_GATEWAY_CALLER_KEYS keys are 32-256 printable ASCII characters "
                "with no comma, colon or space"
            )
        pairs.append((name, key))
    if not pairs:
        raise ValueError("AI_GATEWAY_ENABLED needs AI_GATEWAY_CALLER_KEYS")
    if len({key for _, key in pairs}) != len(pairs):
        raise ValueError("AI_GATEWAY_CALLER_KEYS must not hold a key twice")
    return pairs


# What a chat model is for, as GetSoundAI names them: `agent` a chat with
# tools, `chat` quick words with none, `reasoning` thinking first, no tools.
CHAT_MODEL_USES = ("agent", "chat", "reasoning")


def parse_chat_models(raw: str) -> dict[str, str]:
    """AI_GATEWAY_CHAT_MODELS as use -> model name, or a ValueError naming the
    variable and the rule (ADR ai-gateway/0003 D2)."""
    models: dict[str, str] = {}
    for entry in (part.strip() for part in raw.split(",")):
        if not entry:
            continue
        use, _, name = (part.strip() for part in entry.partition(":"))
        if use not in CHAT_MODEL_USES or not 1 <= len(name) <= 100:
            # The ledger's `model` column holds 100 characters.
            raise ValueError(
                "AI_GATEWAY_CHAT_MODELS entries are use:model, the use one of "
                f"{', '.join(CHAT_MODEL_USES)}, the model at most 100 characters"
            )
        if use in models:
            raise ValueError("AI_GATEWAY_CHAT_MODELS must not name a use twice")
        models[use] = name
    if not models:
        raise ValueError("SOUNDAI_CHAT_KEY needs AI_GATEWAY_CHAT_MODELS")
    return models


class Settings(BaseSettings):
    # extra="ignore": a .env still setting a removed key must not fail boot.
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # A refusal names the setting, never its value: the input holds secrets
        # (MCP_SIGNING_KEY, AUTH_SECRET_KEY…), and pydantic would quote it.
        hide_input_in_errors=True,
    )

    db_url: str = Field(...)
    deploy_environment: str = Field(...)
    auth_algorithm: str = Field(...)
    auth_secret_key: str = Field(...)
    auth_access_token_expire_minutes: int = Field(...)
    sql_admin_username: str = Field(...)
    sql_admin_password: str = Field(...)
    sql_admin_secret_key: str = Field(...)
    neo4j_db_url: str = Field(...)
    neo4j_db_username: str = Field(...)
    neo4j_db_password: str = Field(...)
    redis_host: str = Field(...)
    redis_port: str = Field(...)
    nostr_transfer_from_relay: str = Field(...)
    nostr_transfer_to_relay: str = Field(...)
    nostr_transfer_to_relay2: str | None = Field(None)
    nostr_upload_ta_events_relay: str = Field(...)
    nostr_upload_ta_events_relay_public_url: str = Field(...)
    cutoff_of_valid_graperank_scores: float = Field(...)
    # What an Observer on `graperank` (everyone not moved) is scored with. The
    # worker must already run it. The names are the declared algorithms
    # (`services/algorithm_descriptors.py`), so a wrong one fails the boot.
    standard_score_algorithm: Literal[
        "graperank", "graperank_jacobi", "graperank_v2"
    ] = Field(default="graperank")
    perform_nostr_full_sync: bool = Field(...)
    frontend_url: str = Field(...)
    public_base_url: str = Field(...)
    admin_enabled: bool = Field(default=False)
    admin_whitelisted_pubkeys: str = Field(default="")
    stale_ongoing_brainstorm_request_threshold_hours: float = Field(default=7.0)
    stale_ongoing_brainstorm_request_check_interval_minutes: float = Field(default=30.0)
    block_frequent_graperank_requests: bool = Field(default=False)
    block_frequent_graperank_requests_minutes: int = Field(default=30)
    # Every /user/graperank call per IP, refused or not.
    graperank_ip_rate_limit_per_10_minutes: int = Field(default=30)
    # Our proxy's position from the right of X-Forwarded-For (1 = ingress only).
    trusted_proxy_hops: int = Field(default=1)
    # Per-IP login limits. Generous: carrier NAT, offices and VPNs share one IP.
    login_challenge_rate_limit_per_minute: int = Field(default=60)
    login_verify_rate_limit_per_minute: int = Field(default=30)
    # Verifies that create a new Observer row (throwaway-keypair signups).
    login_new_observer_rate_limit_per_hour: int = Field(default=20)
    # /user/followList: per Observer, with a per-IP backstop. Apart from /graperank's.
    follow_list_observer_rate_limit_per_10_minutes: int = Field(default=20)
    follow_list_ip_rate_limit_per_10_minutes: int = Field(default=60)
    # Origins whose passkeys may open a passkey vault, comma-separated; empty =
    # FRONTEND_URL alone. Each origin's host is its passkeys' relying party, so a
    # staging UI's passkeys open only rows staging's UI wrote.
    passkey_origins: str = Field(default="")
    # Per-IP limits on the vault's unauthenticated half (challenge, open).
    passkey_challenge_rate_limit_per_minute: int = Field(default=30)
    passkey_open_rate_limit_per_minute: int = Field(default=20)
    # Per-IP cap on /.well-known/nostr.json. Generous: verifiers and NAT'd
    # clients batch lookups; this only stops a loop.
    nip05_rate_limit_per_minute: int = Field(default=600)
    # Global kill-switch for the tier scheduler. Default off; enable per environment
    scheduler_enabled: bool = Field(default=False)
    # Max scheduled runs whose publishing may be in flight before admission pauses.
    scheduler_inflight_target: int = Field(default=1)
    # Priority-weighted admission (w=priority+1). Off = strict highest-first.
    scheduler_fairness_enabled: bool = Field(default=False)
    periodic_graperank_pubkey: str = Field(default="")
    # How often the GrapeRank worker is asked to rebuild its graph snapshot; 0 = never.
    graph_snapshot_refresh_seconds: int = Field(default=300)
    # Scorecard database: a second Postgres holding User ids and Scorecards.
    scorecard_db_url: str = Field(default="")
    # How often the count of user nodes without a user_id runs (it reads every node).
    user_id_check_interval_hours: float = Field(default=24.0, gt=0)
    # Flash payments. Off by default so self-hosted and one-click deployments —
    # which have no Flash account — never mount the surface at all. Enabling it
    # without credentials refuses to start (see flash_webhook_service).
    flash_enabled: bool = Field(default=False)
    flash_base_url: str = Field(default="https://dev.server.vault.paywithflash.com")
    flash_api_key: str = Field(default="")
    flash_webhook_secret: str = Field(default="")
    # Set only during a rotation, so deliveries Flash signed before the swap are
    # still accepted. Clearing it is what ends the window.
    flash_webhook_secret_previous: str = Field(default="")
    # Where checkout sends the user back. Empty = {frontend_url}/billing/return.
    # Must exactly match a URL registered in the Flash dashboard.
    flash_checkout_redirect_url: str = Field(default="")
    # Mounts the in-process fake (app/core/flash_fake.py) under the Flash client.
    # Test-only; with no Flash sandbox this is how the paid paths are exercised.
    flash_mock_enabled: bool = Field(default=False)
    # Per-attempt HTTP timeout for Flash reads.
    flash_http_timeout_seconds: float = Field(default=5.0)
    # How long a plan read stays fresh. The pricing page is public, so this is
    # what keeps anonymous traffic off Flash's quota; a price change appears to
    # the second visitor after this long (the first gets the old copy, at most
    # ten minutes older, while it is read again). The last-known-good copy behind
    # it never expires.
    flash_plans_cache_ttl_seconds: int = Field(default=300)
    # Replay window for webhook signatures, per Flash's own reference handler.
    flash_webhook_tolerance_seconds: int = Field(default=300)
    # Periodic billing reconciliation. Unset = follows flash_enabled; set it
    # explicitly only to stop the sweep on its own. See billing_sync_active.
    billing_sync_enabled: bool | None = Field(default=None)
    billing_sync_interval_seconds: int = Field(default=21600)
    # Subscribers re-read from Flash per cycle. Bounded so a backlog drains
    # steadily instead of hammering their API in one burst.
    billing_reconcile_batch: int = Field(default=25)
    # How long since a subscriber was last read from Flash before we ask again.
    billing_reconcile_stale_after_seconds: int = Field(default=21600)
    # A checkout that never confirmed and that Flash no longer knows about is
    # abandoned, not pending: stop re-reading it once the failure is this old.
    # Long enough that the answer has to repeat before we act — the only thing
    # this guards against is Flash answering 200 with an empty list for a
    # subscription that exists, and the discard it usually means is not undone.
    # It also gates what the subscriber is shown, so longer is not free.
    #
    # Deliberately SHORTER than billing_sync_interval_seconds. The window is a
    # minimum age and the sweep can only act on cycle boundaries, so at exactly
    # one interval a row becomes eligible the instant the cycle evaluating it
    # runs — on staging that race was lost by milliseconds and the row waited
    # another six hours. The margin makes the first eligible cycle deterministic.
    billing_abandon_pending_after_seconds: int = Field(default=18000)
    # Replay of events we acknowledged and then dropped.
    billing_replay_batch: int = Field(default=25)
    # How long a claim is honoured before the event is treated as abandoned.
    billing_replay_stale_after_seconds: int = Field(default=300)
    # Replay attempts before an event is left for a human rather than retried.
    billing_replay_max_attempts: int = Field(default=5)
    # Who may see billing. Empty = fall back to admin_whitelisted_pubkeys.
    billing_admin_whitelisted_pubkeys: str = Field(default="")
    # A subscriber not read from Flash within this is reported as stale.
    billing_stale_sync_hours: int = Field(default=24)
    # HTTP base of the shared search relay; ORE-05 is proxied to its /search/pubkeys.
    search_relay_url: str = Field(default="https://search.brainstorm.world")
    # Publish mode. False (default) = only changed scores; True = re-assert
    # every above-cutoff kind-30382 each run. Re-assertion only, not deletes.
    relay_full_sync: bool = Field(default=False)
    # A run with at least this many TAs signs and publishes them in a child process,
    # so signing doesn't slow the API; smaller ones cost less than starting it.
    # 0 = never, always in the server's own process.
    ta_publish_process_threshold: int = Field(default=2000)
    # How many child processes a large run is split over: one per 10,000 TAs, up to
    # this many, and never more than the CPUs less one, which is the server's own.
    # ~50 MB each. A container's CPU limit isn't seen: set 1 where it is below 2.
    ta_publish_max_processes: int = Field(default=2)
    # Scorecard write mode (named when scores were Neo4j properties). True (default) =
    # every scorecard each run; False = only the ones that changed.
    neo4j_full_write: bool = Field(default=True)
    # Clear an observer's out-of-reach Scorecards on its first run after this many
    # days since the last clear; forced runs always clear. <= 0 = forced only.
    neo4j_cleanup_interval_days: int = Field(default=30)
    # Rows per Neo4j write transaction of `scripts/backfill_user_ids.py`, its only
    # user. Kept small: a write holds every node it touches until commit.
    neo4j_write_batch_size: int = Field(default=500, gt=0)
    # --- Trusted Lists (kind-30392 from kind-39999 taggings) ---------------
    # Inclusive floor on the asserter's Rank (0-100) in the Observer's own web
    # of trust. Default 3 is exactly issue #73's "rank > 2" — stated as an
    # inclusive floor so the comparison has no off-by-one. Compared against raw
    # Influence (rank/100) to avoid double-rounding against published Rank.
    trusted_list_min_rank: int = Field(default=3)
    # How many distinct qualifying asserters must have used a Tag for it to
    # enter the dictionary. Issue #73 anticipates raising this, so it is not a
    # literal.
    trusted_list_min_tag_uses: int = Field(default=1)
    # Membership predicate floor: applications >= cutoff (then score >= 1).
    trusted_list_cutoff: int = Field(default=1)
    # Where TLs are published. Empty = fall back to the TA relay, so retargeting
    # to the nip85.* relays is an env change rather than a diff.
    trusted_list_relay: str = Field(default="")
    # Which concept namespaces count for event taggings and tagging headers
    # (ADR trusted-lists/0002 D6): a tagging counts if its concept `z` names
    # any of them. A trust default, so a setting, not a literal. Defaults to
    # the two Brainstorm-UI writes (`config/tagging.config.json`
    # `zHandlePubkeys`): the legacy canonical namespace, then the house
    # instance's. A change to the client's list needs this changed too.
    tagging_honored_namespaces: list[str] = Field(
        default=[
            "82b75e474dda005e912bcbb910391c60c2b89cc7faf5d3c30b7c59a324973833",
            "a68dbf561cfe3da1b76f1e65c7d4d9cc116f79921b38a815fd75cb5460b4b599",
        ]
    )
    # Where a tagged event is looked up to learn its kind or DList (ADR 0002
    # D6), besides the tagging's own relay hint. Every one must answer for a run
    # to trust its view of content (D8). A relay on `search_relay_url`'s host is
    # read with `"search": "include:spam"`, which it needs for anonymous reads.
    trusted_list_target_relays: list[str] = Field(
        default=["wss://search.brainstorm.world"]
    )
    # Where the Assistant keeps the customer's Dictionary (kind 39998/39999):
    # the relay `/setup` designates for those kinds and the Duty Menu offers.
    dictionary_relay: str = Field(default="wss://dcosl.brainstorm.world")
    # Last places `PUT /admin/compromised` looks for a proof event given by id,
    # after the nevent's hints and our own relays: a proof is usually a public
    # note, which neither of ours keeps.
    compromised_proof_relays: list[str] = Field(
        default=["wss://relay.damus.io", "wss://nos.lol", "wss://relay.primal.net"]
    )
    # Published-state-drift backstop: every Nth *scheduled* run for an observer
    # forces a full re-assert on the relay.
    # <= 0 disables the backstop.
    full_sync_every_n_runs: int = Field(default=84)
    # --- Priority support ----------------------------------------------------
    # Unclosed tickets a user may hold at once; `answered` still counts.
    support_max_open_tickets: int = Field(default=5)
    # A filed diagnostics snapshot larger than this (serialized) is rejected.
    support_diagnostics_max_bytes: int = Field(default=10_240)
    # Cadence only. The retention window itself is a constant in the cronjob.
    support_diagnostics_sweep_interval_hours: int = Field(default=6)
    # Open Ranking (ORE) auth posture. When True, every data endpoint requires
    # a valid NWT (ORE-A) and answers ONLY from the signer's own observer
    # perspective (a client-supplied `pov` is ignored). When False (default),
    # the endpoints are open/unauthenticated and use the public global observer
    # plus any client-supplied `pov` per ORE-01.
    open_ranking_require_auth: bool = Field(default=False)
    # Longest NWT lifetime (exp minus iat/created_at) accepted, in seconds.
    open_ranking_nwt_max_lifetime_seconds: int = Field(default=3600)
    # --- Brainstorm MCP and its OAuth 2.1 authorization server ----------------
    # (ADR public-mcp/0001). Off by default: mounts /mcp, /oauth/* and
    # /.well-known/oauth-* only where an operator turned it on.
    mcp_enabled: bool = Field(default=False)
    # The MCP's public origin: the OAuth issuer and every access token's `aud`;
    # the MCP endpoint is this + /mcp (ADR public-mcp/0001 D25: the site's own
    # host, the ingress routes /mcp, /oauth/ and /.well-known/oauth- here). An
    # origin: https, or http on localhost/127.0.0.1.
    mcp_public_url: str = Field(default="https://brainstorm.world")
    # The secret access tokens are signed with, HS512 (ADR public-mcp/0001 D26):
    # "hs512:" + base64url (no padding) of at least 64 random bytes. Deprecated
    # until the rotation: the legacy P-256 PEM (signs ES256, a startup warning).
    # A secret; required when MCP_ENABLED.
    mcp_signing_key: str = Field(default="", repr=False)
    # The key MCP_SIGNING_KEY replaced, for verifying only: a previous "hs512:"
    # secret, or the former P-256 PEM (ES256 tokens from before D26). Rotate by
    # moving the old key here and a new one into MCP_SIGNING_KEY; tokens signed
    # by the old key keep working until they expire. Remove it after
    # MCP_ACCESS_TOKEN_MINUTES. Optional; a secret.
    mcp_signing_key_previous: str = Field(default="", repr=False)
    # The Relay MCP, named in this MCP's instructions with the person's npub.
    mcp_relay_url: str = Field(default="https://search.brainstorm.world/mcp")
    mcp_access_token_minutes: int = Field(default=60, gt=0)
    # A refresh token unused this long ends its grant (sliding: each refresh renews it).
    mcp_refresh_token_days: int = Field(default=30, gt=0)
    # A refresh token replaced less than this long ago, presented again by its
    # own client, is a retry of a refresh whose answer was lost: it rotates
    # again instead of ending the grant. 0 turns the grace off.
    mcp_refresh_reuse_grace_seconds: int = Field(default=30, ge=0, le=300)
    # MCP requests one signed-in person may make in a minute, every app together.
    mcp_rate_limit_per_minute: int = Field(default=60, gt=0)
    # Per-IP limit on each /oauth/* endpoint, per minute. Generous: hosted apps
    # (Claude.ai, ChatGPT) reach /oauth/token for all their users from a few
    # shared addresses. Refreshes are also limited per grant (rate_limiting.py).
    oauth_rate_limit_per_minute: int = Field(default=300, gt=0)
    # Per-IP limit on /oauth/register, per hour: each registration is a row
    # anyone can make. Raise it for an app that registers (DCR) for all its
    # users from a few shared addresses.
    oauth_register_rate_limit_per_hour: int = Field(default=600, gt=0)
    # Per-IP limit, per minute, on client metadata documents fetched (cache
    # misses at /oauth/authorize): each is an outbound fetch and a Redis entry.
    oauth_client_document_fetches_per_minute: int = Field(default=30, gt=0)
    # Registrations no grant uses yet (forgotten after a day). Past this many,
    # /oauth/register answers 503 with Retry-After until the sweep catches up.
    mcp_max_unused_clients: int = Field(default=50000, gt=0)
    # Private-use callback schemes taken from apps without a reverse-DNS
    # scheme (RFC 8252 § 7.1). Comma-separated; the blocklist wins over it.
    mcp_app_schemes: str = Field(default="cursor,vscode,vscode-insiders,windsurf,zed")
    # Browser origins allowed to call POST /mcp besides this deployment's own and
    # loopback ones (ADR public-mcp/0001 D24): comma-separated exact origins
    # (scheme://host[:port]); "*" allows any well-formed origin (the escape
    # hatch). A request with no Origin is always allowed.
    mcp_allowed_origins: str = Field(default="")
    # --- AI gateway (ADR ai-gateway/0001) -------------------------------------
    # The metered gateway to GetSoundAI's OpenAI-compatible model server:
    # /ai/v1/models, /ai/v1/chat/completions, /user/aiUsage and
    # /admin/aiUsage/{pubkey}. Each call is charged to the reader its `user`
    # names and limited by their Policy's ai_token_limit. Off by default.
    ai_gateway_enabled: bool = Field(default=False)
    # SoundAI's /v1 root; https only.
    soundai_base_url: str = Field(
        default="https://brainstorm-nostr-observer.getsoundai.ai/v1"
    )
    # The key GetSoundAI issued for this deployment. A secret; required when
    # AI_GATEWAY_ENABLED. Never forwarded to a caller, never logged.
    soundai_observer_key: str = Field(default="", repr=False)
    # Model names a call may ask for, comma-separated.
    ai_gateway_models: str = Field(default="brainstorm-observer")
    # GetSoundAI's chat key (ADR ai-gateway/0003): its models are called with it,
    # the ones above with the Observer's. A secret, as that is. Empty: no chat
    # model is offered, and readers' chats use the models above.
    soundai_chat_key: str = Field(default="", repr=False)
    # The chat key's /v1 root; https only. Empty: SOUNDAI_BASE_URL.
    soundai_chat_base_url: str = Field(default="")
    # The chat key's models, as comma-separated `use:model`.
    ai_gateway_chat_models: str = Field(
        default=(
            "agent:brainstorm-chat-agent,chat:brainstorm-chat,"
            "reasoning:brainstorm-chat-reasoning"
        )
    )
    # Calls at once in this process on the chat key, apart from the Observer
    # key's: neither waits for the other.
    ai_gateway_max_concurrent_chat_calls: int = Field(default=1, gt=0)
    # Who may call the gateway: comma-separated `name:key` entries (the Observer
    # service as `observer:<key>`, a benchmark as `bench:<key>`). The name goes
    # in the ledger; one name may hold two keys while one is rotated out. A
    # secret; required when AI_GATEWAY_ENABLED.
    ai_gateway_caller_keys: str = Field(default="", repr=False)
    # Chat calls at once in this process; past it a call is told to come back.
    # A SoundAI staging key takes one at a time.
    ai_gateway_max_concurrent_calls: int = Field(default=1, gt=0)
    # After a service's call for a reader is admitted under the limit, that
    # same service's calls for the reader are admitted for this long too, past
    # the limit, so a print is never stopped between its calls. Never for a
    # reader's own calls (ADR ai-gateway/0002 D9). 0 turns grace off.
    ai_quota_grace_seconds: int = Field(default=600, ge=0)
    # --- Account labels (app/services/label_service.py) -----------------------
    # What the labelling service presents to /internal/labels, 32 characters or
    # more. A secret. Empty: that surface answers 404 and nothing is labelled.
    label_service_key: str = Field(default="", repr=False)
    # Hold accounts with a confirmed scam or impersonation label at 0 in every
    # GrapeRank run. Off, labels are only recorded.
    labels_enforce: bool = Field(default=False)
    # Answer /labels with confirmed labels, for the UI to warn. Off, it answers none.
    labels_public: bool = Field(default=False)
    # --- AI gateway for signed-in readers (ADR ai-gateway/0002) ---------------
    # /user/ai/v1/models and /user/ai/v1/chat/completions: a reader's own app
    # calls SoundAI with their session, charged to them. Needs
    # AI_GATEWAY_ENABLED. Off by default: until each Policy has an
    # ai_token_limit, every Policy is uncapped.
    ai_gateway_readers_enabled: bool = Field(default=False)
    # Of the process's slots, the most readers' calls may hold together, so
    # some can be kept for the Observer. At most AI_GATEWAY_MAX_CONCURRENT_CALLS.
    ai_gateway_max_reader_calls: int = Field(default=1, gt=0)
    # Calls one reader may have running at once in this process, on each key.
    ai_gateway_max_calls_per_reader: int = Field(default=1, gt=0)
    # Chat calls one reader may make a minute, across replicas (Redis).
    ai_gateway_reader_calls_per_minute: int = Field(default=30, gt=0)

    @field_validator("label_service_key")
    @classmethod
    def _label_service_key_is_long(cls, value: str) -> str:
        if value and not _CALLER_KEY.fullmatch(value):
            raise ValueError(
                "LABEL_SERVICE_KEY is 32-256 printable ASCII characters "
                "with no comma or space"
            )
        return value

    @model_validator(mode="after")
    def _ai_gateway_needs_keys_and_https(self) -> "Settings":
        if self.ai_gateway_readers_enabled and not self.ai_gateway_enabled:
            raise ValueError("AI_GATEWAY_READERS_ENABLED needs AI_GATEWAY_ENABLED")
        if (
            self.ai_gateway_readers_enabled
            and self.ai_gateway_max_reader_calls > self.ai_gateway_max_concurrent_calls
        ):
            raise ValueError(
                "AI_GATEWAY_MAX_READER_CALLS must be at most "
                "AI_GATEWAY_MAX_CONCURRENT_CALLS"
            )
        # Checked only when on, so a deployment without the gateway needs none.
        if not self.ai_gateway_enabled:
            return self
        if not self.soundai_observer_key.strip():
            raise ValueError("AI_GATEWAY_ENABLED needs SOUNDAI_OBSERVER_KEY")
        if not self.soundai_observer_key.isascii():
            # It goes in a header: a request that can't be built is a 500.
            raise ValueError("SOUNDAI_OBSERVER_KEY must be ASCII")
        base = urlsplit(self.soundai_base_url)
        if base.scheme != "https" or not base.hostname:
            raise ValueError("SOUNDAI_BASE_URL must be an https:// URL with a host")
        parse_caller_keys(self.ai_gateway_caller_keys)
        models = [m.strip() for m in self.ai_gateway_models.split(",") if m.strip()]
        if not models or any(len(m) > 100 for m in models):
            # The ledger's `model` column holds 100 characters.
            raise ValueError(
                "AI_GATEWAY_MODELS needs 1+ model names of at most 100 characters"
            )
        if not self.soundai_chat_key.strip():
            return self
        if not self.soundai_chat_key.isascii():
            raise ValueError("SOUNDAI_CHAT_KEY must be ASCII")
        if self.soundai_chat_base_url.strip():
            chat_base = urlsplit(self.soundai_chat_base_url.strip())
            if chat_base.scheme != "https" or not chat_base.hostname:
                raise ValueError(
                    "SOUNDAI_CHAT_BASE_URL must be an https:// URL with a host"
                )
        if set(models) & set(parse_chat_models(self.ai_gateway_chat_models).values()):
            # A model is called with one key: which, would be a guess.
            raise ValueError(
                "a model must not be in both AI_GATEWAY_MODELS and "
                "AI_GATEWAY_CHAT_MODELS"
            )
        return self

    @model_validator(mode="after")
    def _mcp_needs_a_signing_key_and_an_origin(self) -> "Settings":
        # Checked only when on, so a deployment without the MCP needs neither.
        if not self.mcp_enabled:
            return self
        from app.utils.auth.mcp_keys import (
            check_public_origin,
            previous_key,
            signing_key,
        )
        from app.utils.auth.mcp_origins import parse_allowed_origins

        self.mcp_public_url = check_public_origin(self.mcp_public_url)
        parse_allowed_origins(self.mcp_allowed_origins)
        if not self.mcp_signing_key.strip():
            raise ValueError(
                "MCP_ENABLED needs MCP_SIGNING_KEY ('hs512:' + base64url of 64 bytes)"
            )
        session_key = self.auth_secret_key.encode("utf-8")
        signer = signing_key(self.mcp_signing_key)
        if signer.verify_key == session_key:
            # D4: the MCP's key is never the sessions'.
            raise ValueError("MCP_SIGNING_KEY must not be AUTH_SECRET_KEY")
        if self.mcp_signing_key_previous.strip():
            # Nor the key it replaced: PREVIOUS verifies tokens, so a session
            # key there would let whoever holds AUTH_SECRET_KEY mint them.
            if previous_key(self.mcp_signing_key_previous).verify_key == session_key:
                raise ValueError("MCP_SIGNING_KEY_PREVIOUS must not be AUTH_SECRET_KEY")
        return self

    @property
    def billing_sync_active(self) -> bool:
        """Whether the billing reconciliation loop should run.

        Follows `flash_enabled` unless overridden, because the two being
        separately switchable is not a conservative default — a configured Flash
        with the sweep off grants tiers and never takes them back, which leaks
        quietly rather than failing.

        The override exists because `flash_enabled=false` is not a safe way to
        stop the sweep once live: it unmounts the webhook route, so Flash's
        deliveries 404, exhaust their few retries and are lost for good.
        """
        if self.billing_sync_enabled is None:
            return self.flash_enabled
        return self.billing_sync_enabled


settings = Settings()
