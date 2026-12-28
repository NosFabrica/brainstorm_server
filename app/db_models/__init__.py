import enum
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncAttrs
from sqlalchemy.ext.declarative import declared_attr
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.utils.auth.auth_util import generate_secure_password
from app.utils.shorturl_entities import EntityKind


class BrainstormRequestStatus(enum.Enum):
    WAITING = "waiting"
    ONGOING = "ongoing"
    SUCCESS = "success"
    FAILURE = "failure"


class SchedulingSource(enum.Enum):
    """Who put a user on their scheduling policy. Billing declines to overrule ADMIN."""

    DEFAULT = "default"
    BILLING = "billing"
    ADMIN = "admin"


class TriggerSource(enum.Enum):
    MANUAL = "manual"
    SCHEDULED = "scheduled"
    ADMIN = "admin"
    PERIODIC = "periodic"


class SupportTicketStatus(enum.Enum):
    """Known values only; the column is an open set with no CHECK."""

    OPEN = "open"
    ANSWERED = "answered"
    CLOSED = "closed"


class SupportAuthor(enum.Enum):
    USER = "user"
    SUPPORT = "support"


class SupportEventType(enum.Enum):
    """Known values only; the column is an open set with no CHECK."""

    OPENED = "opened"
    CLOSED = "closed"
    REOPENED = "reopened"
    RECATEGORIZED = "recategorized"


class Base(DeclarativeBase, AsyncAttrs):
    pass


class TimestampMixin(object):
    @declared_attr
    def __tablename__(cls):
        return cls.__name__.lower()

    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )


class BrainstormRequest(TimestampMixin, Base):
    __tablename__ = "brainstorm_request"
    private_id: Mapped[int] = mapped_column(primary_key=True)
    password: Mapped[str] = mapped_column(
        String(128),
        default=generate_secure_password,
        nullable=False,
    )
    status: Mapped[str] = mapped_column(
        String(128),
        default=BrainstormRequestStatus.WAITING.value,
        server_default=BrainstormRequestStatus.WAITING.value,
    )
    status_ta_publication: Mapped[str] = mapped_column(
        String(128),
        default=BrainstormRequestStatus.WAITING.value,
        server_default=BrainstormRequestStatus.WAITING.value,
    )
    status_internal_brainstorm_publication: Mapped[str] = mapped_column(
        String(128),
        default=BrainstormRequestStatus.WAITING.value,
        server_default=BrainstormRequestStatus.WAITING.value,
        nullable=True,
    )
    count_values: Mapped[str] = mapped_column(String, nullable=True)
    error: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    parameters: Mapped[str] = mapped_column(String, nullable=False)
    algorithm: Mapped[str] = mapped_column(String, nullable=False)
    # The revision of `algorithm` that scored this run, as the worker reported it.
    algorithm_revision: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pubkey: Mapped[str] = mapped_column(String, nullable=True)
    graperank_preset_used: Mapped[str] = mapped_column(String, nullable=True)
    graperank_params: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Wall-clock seconds to publish this run's TAs (set on publish success).
    # Feeds the scheduler's measured median publish duration.
    publish_duration_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    # manual/scheduled/admin/periodic — drives priority-lane routing.
    trigger_source: Mapped[str] = mapped_column(
        String(128),
        nullable=False,
        server_default=TriggerSource.MANUAL.value,
        default=TriggerSource.MANUAL.value,
    )
    # Per-run "force a full re-assert" override (published-state-drift repair).
    # Nullable: NULL/false = delta as usual; true = this run re-asserts the full
    # above-cutoff state on the relay. Set by the admin resync endpoint and the
    # every-Nth scheduled backstop.
    force_full_relay: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, server_default="false"
    )
    # Same for the Neo4j score write: true = write every scorecard and clear the
    # Observer's scores on nodes it no longer reaches.
    force_full_neo4j: Mapped[bool | None] = mapped_column(
        Boolean, nullable=True, server_default="false"
    )

    __table_args__ = (
        Index(
            "ix_brainstorm_request_pubkey_created_at", "pubkey", text("created_at DESC")
        ),
        Index("ix_brainstorm_request_created_at", text("created_at DESC")),
        # For the Scheduler's cycle: `in_pipeline_condition` and
        # `failed_run_condition` (brainstorm_request_repo) in SQL.
        Index(
            "ix_brainstorm_request_in_pipeline",
            "updated_at",
            postgresql_where=text(
                "status IN ('waiting', 'ongoing') OR (status = 'success'"
                " AND status_ta_publication IN ('waiting', 'ongoing'))"
            ),
        ),
        Index(
            "ix_brainstorm_request_failed",
            "updated_at",
            postgresql_where=text(
                "status = 'failure' OR (status = 'success'"
                " AND status_ta_publication = 'failure')"
            ),
        ),
    )


class BrainstormNostrRelayTransfer(TimestampMixin, Base):
    __tablename__ = "brainstorm_nostr_relay_transfer"
    private_id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    completed: Mapped[bool] = mapped_column(Boolean, default=False)
    oldest: Mapped[int] = mapped_column(Integer, nullable=True)
    events: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[float] = mapped_column(Float, default=0)

    __table_args__ = (
        UniqueConstraint("kind", name="uq_brainstorm_nostr_relay_transfer_kind"),
    )


LOGIN_CLIENT_TAG_LENGTH = 64
LOGIN_CLIENT_LENGTH = 255


class BrainstormNsec(TimestampMixin, Base):
    __tablename__ = "brainstorm_nsec"
    nsec: Mapped[str] = mapped_column(String, nullable=False)
    encrypted_nsec: Mapped[str] = mapped_column(String, nullable=True)
    pubkey: Mapped[str] = mapped_column(String, primary_key=True)
    # The public half of the nsec and its NIP-05 local-part, stored so the
    # well-known lookup never decrypts. Null only until the startup backfill.
    assistant_pubkey: Mapped[str | None] = mapped_column(String, nullable=True)
    nip05_local_part: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )
    last_time_triggered_graperank = mapped_column(DateTime, nullable=True)
    last_time_calculated_graperank = mapped_column(DateTime, nullable=True)
    # Freshness clock: set only on a successful TA publish. Drives scheduling.
    last_time_published_graperank = mapped_column(DateTime, nullable=True)
    # Set once the Assistant's kind-0 profile has been published (see
    # assistant_profile_service). Null = never published: the TA upload task
    # publishes it best-effort before the observer's first TA batch and sets
    # this, so scores are never authored by a profile-less key.
    assistant_kind0_published_at = mapped_column(DateTime, nullable=True)
    graperank_preset: Mapped[str] = mapped_column(String, nullable=True)
    graperank_custom_params: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # The algorithm this Observer's runs use; a new request snapshots it.
    score_algorithm: Mapped[str] = mapped_column(
        String, nullable=False, server_default="graperank"
    )
    last_published_pubkeys: Mapped[bytes | None] = mapped_column(
        LargeBinary, nullable=True
    )
    last_published_graperank_request_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("brainstorm_request.private_id"),
        nullable=True,
    )
    # Scheduled deltas published since this observer's last successful full run.
    # Drives the every-Nth full backstop (FULL_SYNC_EVERY_N_RUNS). Counts
    # scheduled runs only; reset to 0 after a successful full run.
    runs_since_full: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0
    )
    # Last clear of this observer's out-of-reach Neo4j scores (NEO4J_CLEANUP_INTERVAL_DAYS).
    last_neo4j_cleanup_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    # The scheduling policy this user is assigned to (see the Scheduling table).
    # NULL = the default policy (is_default row). Assigned by admins / a future
    # service; NULL avoids any backfill for pre-existing users.
    scheduling_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("scheduling.id"),
        nullable=True,
    )
    # Barred from paid entitlement regardless of payment. Deliberately separate
    # from scheduling_source: "blocked", "comped" and "billing-controlled" are
    # three different states and must stay distinguishable. A blocked user is
    # still charged until they cancel, so cancellation must never be gated on it.
    billing_blocked: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    # Session tokens minted under an older version are rejected (sign out everywhere).
    session_version: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0
    )
    # The customer's choice for their Assistant's Treasure Map (its own kind
    # 10040): list its live duties, or none. Off until the first Turn on; only
    # POST /user/assistantTreasureMap writes it.
    treasure_map_on: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    # See SchedulingSource. Billing only overwrites when this isn't ADMIN, so a
    # comped user survives a lapse and stays distinguishable from a bug.
    scheduling_source: Mapped[str] = mapped_column(
        String,
        nullable=False,
        server_default=SchedulingSource.DEFAULT.value,
        default=SchedulingSource.DEFAULT.value,
    )
    # The login client that created the account; null when created another way.
    signup_client: Mapped[str | None] = mapped_column(
        String(LOGIN_CLIENT_LENGTH), nullable=True
    )


class LoginClient(Base):
    """One row per (user, client) they logged in from; see auth_service."""

    __tablename__ = "login_client"
    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    pubkey: Mapped[str] = mapped_column(
        String,
        ForeignKey("brainstorm_nsec.pubkey", ondelete="CASCADE"),
        nullable=False,
    )
    client_tag: Mapped[str | None] = mapped_column(
        String(LOGIN_CLIENT_TAG_LENGTH), nullable=True
    )
    origin_host: Mapped[str | None] = mapped_column(
        String(LOGIN_CLIENT_LENGTH), nullable=True
    )
    client: Mapped[str | None] = mapped_column(
        String(LOGIN_CLIENT_LENGTH),
        Computed("coalesce(client_tag, origin_host)", persisted=True),
    )
    login_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default=text("1")
    )
    first_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    last_seen: Mapped[datetime] = mapped_column(DateTime, nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "pubkey",
            "client",
            name="uq_login_client_pubkey_client",
            postgresql_nulls_not_distinct=True,
        ),
    )


# Scheduling policies ("tiers"). DB-driven so policies (and their config) can be
# added/renamed/retuned without a code change — full admin CRUD later, or an
# external service writing rows. Referenced by BrainstormNsec.scheduling_id.
# The interactive lanes (Admin / Manual / House) are hardcoded and higher
# priority than anything here — they never live in this table.
class Scheduling(TimestampMixin, Base):
    __tablename__ = "scheduling"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    name: Mapped[str] = mapped_column(String, nullable=False)
    # How often a user on this policy is recalculated (consumed by the
    # scheduler, issue 03). Stored in seconds for uniform, sub-day granularity.
    schedule_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False)
    # Scheduling priority; higher is served first. Policies sharing a priority
    # share a lane (issue 02/03 routing).
    priority: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0
    )
    # Per-policy on/off. Disabled = users on this policy are not auto-scheduled
    # (honored by the scheduler in issue 03); admins can pause a policy without
    # deleting it. Separate from the global SCHEDULER_ENABLED kill-switch.
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true", default=True
    )
    # Per-tier manual-recalc quota: at most `limit` successfully-published manual
    # runs per rolling `window` (issue 04). Default 20 / 7 days.
    manual_quota_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="20", default=20
    )
    manual_quota_window_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="604800", default=604800
    )
    # Exactly one row is the default, used for users with no explicit assignment.
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    # Whether this policy may reach /billing/plans. Off by default so an
    # internal policy cannot leak onto a public pricing page by being created.
    is_public: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    # Entitlement: users on this policy may open support tickets (ADR 0003).
    support_included: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    # Entitlement: users on this policy may choose their score algorithm and
    # edit their weights (`services/score_tuning.py`).
    score_tuning_included: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    # The AI gateway's token allowance (ADR ai-gateway/0001): at most this many
    # SoundAI tokens (prompt + completion) per rolling window. Null is uncapped,
    # 0 is no AI at all.
    ai_token_limit: Mapped[int | None] = mapped_column(
        Integer, nullable=True, default=None
    )
    ai_token_window_seconds: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="2592000", default=2592000
    )

    __table_args__ = (
        # At most one default policy: partial unique index over the truthy rows.
        Index(
            "uq_scheduling_single_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default"),
        ),
    )


# What a Flash plan grants, and whether we sell it. Data rather than config:
# dev and production are separate vaults with different UUIDs, so the mapping
# travels with the database.
#
# A mapping and nothing more. Price, currency, billing period, name, ordering
# and copy were transcribed here by hand while Flash had no way to read a plan
# back — which is how staging recorded ten cents in dollars for a plan Flash
# prices at a hundred sats, for weeks, with nothing able to notice. Flash
# returns plan objects now, so every one of those columns is gone and
# `GET /services/{id}` is the answer. Do not add one back.
class BillingPlan(TimestampMixin, Base):
    __tablename__ = "billing_plan"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    flash_service_id: Mapped[str] = mapped_column(String, nullable=False)
    flash_plan_id: Mapped[str] = mapped_column(String, nullable=False)
    # The policy this plan grants. It IS the tier: several plans may point at
    # one policy (monthly beside yearly, a replacement beside the row it
    # retires) and all of them grant identically.
    scheduling_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("scheduling.id"), nullable=False
    )
    # Whether WE sell it — deliberately not Flash's `status`, which says
    # whether THEY offer it. We may map only a subset of what they offer, and
    # withdrawing a plan from sale is our decision alone. Sellable and nothing
    # else: never filtered in the entitlement lookup.
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true", default=True
    )

    __table_args__ = (
        UniqueConstraint(
            "flash_service_id", "flash_plan_id", name="uq_billing_plan_flash_ids"
        ),
    )


# Why a user is on the tier they're on. Never consulted to decide whether they
# are paid — that is the scheduling assignment, and Flash's API is the authority.
class UserSubscription(TimestampMixin, Base):
    __tablename__ = "user_subscription"
    pubkey: Mapped[str] = mapped_column(String, primary_key=True)
    flash_subscription_id: Mapped[str] = mapped_column(
        String, nullable=False, index=True
    )
    flash_subscriber_id: Mapped[str | None] = mapped_column(String, nullable=True)
    billing_plan_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("billing_plan.id"), nullable=False
    )
    # What we actually granted, distinct from billing_plan.scheduling_id (the
    # rule). They diverge the moment a plan is retuned; revocation removes what
    # was granted, and the divergence report compares this against the live
    # assignment. NULL = recorded but nothing granted.
    granted_scheduling_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("scheduling.id"), nullable=True
    )
    # Flash's status verbatim, unvalidated: their set is documented as open, so
    # an unrecognised value must land here intact rather than be coerced.
    flash_status: Mapped[str] = mapped_column(String, nullable=False)
    current_period_start: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_billing_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    trial_end_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    cancel_effective_date: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    # Where Flash says to manage this subscription, recorded as read. Stored
    # because re-asking Flash would put every signed-in page view behind their
    # API; nullable because a row predates the column until its next sync.
    portal_url: Mapped[str | None] = mapped_column(String, nullable=True)
    # Flash's `pricingSnapshot` — what THIS subscriber is charged, as at the
    # moment they bought, rather than what the plan lists today. Null is
    # unpriced, never zero: zero renders as "Free" to someone being charged.
    # A row predating the column is unpriced until its next sync.
    pricing_amount_minor: Mapped[int | None] = mapped_column(Integer, nullable=True)
    pricing_currency: Mapped[str | None] = mapped_column(String, nullable=True)
    pricing_billing_interval: Mapped[str | None] = mapped_column(String, nullable=True)
    # Kept, but off the wire: Flash's subscription object has no payment-method
    # field, so this is structurally always null. Re-exposing it is one line the
    # day they publish one; inferring it is how we'd invent a payment method.
    rail: Mapped[str | None] = mapped_column(String, nullable=True)
    # Newest event timestamp seen for this subscriber; never moves backwards.
    last_event_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_sync_error: Mapped[str | None] = mapped_column(String, nullable=True)
    # When the *current* error first appeared. `last_synced_at` moves on every
    # attempt and `updated_at` on every write, so neither can answer "how long
    # has this been failing" — which is the only question that separates a
    # blip from something that will never resolve. Cleared by a successful read.
    sync_error_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


# Inbound Flash webhooks. An inbox, not a ledger — never read to decide whether
# someone is paid; that comes from Flash's API. It collapses Flash's retries,
# recovers events we acknowledged then dropped, and preserves statuses we don't
# yet map. Rows are committed before the 200, because Flash stops retrying after
# a few attempts and never replays.
class FlashWebhookEvent(TimestampMixin, Base):
    __tablename__ = "flash_webhook_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Unconstrained: unrecognised events are recorded, never rejected.
    event: Mapped[str] = mapped_column(String, nullable=False)
    # When the event happened, per Flash's body. The ordering signal.
    event_timestamp: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # When Flash *attempted delivery*, from the signature header. A retry of an
    # old event carries a newer value, so this orders nothing — audit only.
    delivery_timestamp: Mapped[int] = mapped_column(Integer, nullable=False)
    subscription_id: Mapped[str | None] = mapped_column(
        String, nullable=True, index=True
    )
    # Nullable only because a row can predate the payload column; Flash's
    # deliveries carry no personal data, so nothing here expires.
    payload: Mapped[dict | None] = mapped_column(JSONB, nullable=True)
    # Claimed by a worker, so the recovery sweep can tell "in progress" from
    # "abandoned". Written from the entitlement slice onward.
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True
    )
    processed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0
    )
    process_error: Mapped[str | None] = mapped_column(String, nullable=True)
    # Who settled this by hand, and as what. Null for everything the automatic
    # path decided — a hand-granted entitlement should be as traceable as one a
    # webhook produced.
    resolved_by: Mapped[str | None] = mapped_column(String, nullable=True)
    resolution: Mapped[str | None] = mapped_column(String, nullable=True)
    # Identity of one delivery. UNIQUE is what makes a retry a no-op.
    dedupe_key: Mapped[str] = mapped_column(String, nullable=False, unique=True)


# Built-in GrapeRank presets. One row per template (DEFAULT, PERMISSIVE, RESTRICTIVE).
# Seeded by migration with factory defaults, edited via admin endpoint.
class GrapeRankPreset(TimestampMixin, Base):
    __tablename__ = "graperank_preset"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    rigor: Mapped[float] = mapped_column(Float, nullable=False)
    attenuation_factor: Mapped[float] = mapped_column(Float, nullable=False)
    follow_rating: Mapped[float] = mapped_column(Float, nullable=False)
    follow_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    mute_rating: Mapped[float] = mapped_column(Float, nullable=False)
    mute_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    report_rating: Mapped[float] = mapped_column(Float, nullable=False)
    report_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    follow_confidence_of_observer: Mapped[float] = mapped_column(Float, nullable=False)
    verified_followers_influence_cutoff: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    verified_reporters_influence_cutoff: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    verified_muters_influence_cutoff: Mapped[float] = mapped_column(
        Float, nullable=False
    )


class CompromisedPubkey(TimestampMixin, Base):
    """An account whose key is compromised. Every Observer asserts it at rank 0
    and no run stores or whitelists a score for it (app/services/compromised_service.py).
    Added and removed by admins (`/admin/compromised`)."""

    __tablename__ = "compromised_pubkey"
    pubkey: Mapped[str] = mapped_column(String, primary_key=True)  # hex
    # The event showing the compromise, whole and signature-checked: whoever holds
    # the key now can delete it from the relays, so its id alone would point at
    # nothing. `proof_event_id` is its id, for listing.
    proof_event: Mapped[dict] = mapped_column(JSONB, nullable=False)
    proof_event_id: Mapped[str] = mapped_column(String, nullable=False)
    # The owner's new key, once known (hex).
    successor_pubkey: Mapped[str | None] = mapped_column(String, nullable=True)
    # The new account's own post about the move (hex id), shown with it so readers
    # hear it from the owner. Its author can't be the compromised key, so the id
    # is enough: nobody but the owner can delete it.
    successor_event_id: Mapped[str | None] = mapped_column(String, nullable=True)
    # From when the key may have been in someone else's hands (naive UTC), when
    # the admin knows it: the owner's account of it, earlier than marking. Unset,
    # the public `since` is `created_at`.
    compromised_since: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    added_by: Mapped[str | None] = mapped_column(String, nullable=True)  # admin pubkey
    # When a zeroing was last asked for (every PUT): one that hasn't reported since
    # is pending. A metadata edit (PATCH) doesn't move it, so it zeroes nothing.
    zero_requested_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    # The last zeroing's outcome (`compromised_service.ZeroReport`, or its error).
    last_zeroed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_zero_report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class BlockedPubkey(TimestampMixin, Base):
    """An account our services don't show, held at rank 0 like a compromised one
    (app/services/blocked_service.py). Private: only the account, who blocked it
    and a case number are kept, never why or what it posted. Added and removed by
    admins (`/admin/blocked`)."""

    __tablename__ = "blocked_pubkey"
    pubkey: Mapped[str] = mapped_column(String, primary_key=True)  # hex
    # Our own reference to the case file kept elsewhere; never an event id or link.
    case_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    added_by: Mapped[str | None] = mapped_column(String, nullable=True)  # admin pubkey
    # The zeroing's bookkeeping, as on `CompromisedPubkey`.
    zero_requested_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    last_zeroed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_zero_report: Mapped[dict | None] = mapped_column(JSONB, nullable=True)


class LabelCampaign(TimestampMixin, Base):
    """Posts many accounts share, found by the labelling service and judged harmful.
    Once an admin confirms it, every account in it gets its label
    (app/services/label_service.py)."""

    __tablename__ = "label_campaign"
    id: Mapped[str] = mapped_column(String, primary_key=True)  # the service's own key
    label: Mapped[str] = mapped_column(String, nullable=False)
    bot: Mapped[bool] = mapped_column(Boolean, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    # [{"pubkey": hex, "event_ids": [hex]}]: the accounts that were read.
    examples: Mapped[list] = mapped_column(JSONB, nullable=False)
    accounts: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AccountLabel(TimestampMixin, Base):
    """What an account is labelled, one row per label, as it stands now. Only a
    `confirmed` one has any effect (app/services/label_service.py)."""

    __tablename__ = "account_label"
    pubkey: Mapped[str] = mapped_column(String, primary_key=True)  # hex
    label: Mapped[str] = mapped_column(String, primary_key=True)
    state: Mapped[str] = mapped_column(String, nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    evidence: Mapped[str] = mapped_column(Text, nullable=False)
    event_ids: Mapped[list] = mapped_column(JSONB, nullable=False)
    # For an impersonation, the account it copies (hex).
    copies: Mapped[str | None] = mapped_column(String, nullable=True)
    campaign: Mapped[str | None] = mapped_column(String, nullable=True)
    source: Mapped[str] = mapped_column(String, nullable=False)
    # Whether somebody's GrapeRank scored it when it was found.
    scored: Mapped[bool] = mapped_column(Boolean, nullable=False)
    # An admin's pubkey, or `service` / `campaign`: only those two are overwritten.
    decided_by: Mapped[str | None] = mapped_column(String, nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Past it the label has no effect until it is found again.
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The account's own words, waiting for an admin while `appealed_at` is set.
    appeal: Mapped[str | None] = mapped_column(Text, nullable=True)
    appealed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AccountLabelHistory(Base):
    """Every change of a label or a campaign, only ever added to. A campaign's
    decision is one row, not one per account in it."""

    __tablename__ = "account_label_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pubkey: Mapped[str | None] = mapped_column(String, nullable=True)
    campaign: Mapped[str | None] = mapped_column(String, nullable=True)
    label: Mapped[str] = mapped_column(String, nullable=False)
    state: Mapped[str] = mapped_column(String, nullable=False)
    by: Mapped[str] = mapped_column(String, nullable=False)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


class GrapeRankPresetHistory(Base):
    __tablename__ = "graperank_preset_history"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    preset_id: Mapped[str] = mapped_column(String, nullable=False, index=True)
    rigor: Mapped[float] = mapped_column(Float, nullable=False)
    attenuation_factor: Mapped[float] = mapped_column(Float, nullable=False)
    follow_rating: Mapped[float] = mapped_column(Float, nullable=False)
    follow_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    mute_rating: Mapped[float] = mapped_column(Float, nullable=False)
    mute_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    report_rating: Mapped[float] = mapped_column(Float, nullable=False)
    report_confidence: Mapped[float] = mapped_column(Float, nullable=False)
    follow_confidence_of_observer: Mapped[float] = mapped_column(Float, nullable=False)
    verified_followers_influence_cutoff: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    verified_reporters_influence_cutoff: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    verified_muters_influence_cutoff: Mapped[float] = mapped_column(
        Float, nullable=False
    )
    change_type: Mapped[str] = mapped_column(String, nullable=False)
    changed_by: Mapped[str | None] = mapped_column(String, nullable=True)
    changed_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )


# --------------------------------------------------------------------------
# Taggings (kind-39999) — the input set for Trusted Lists.
# See engineering-team/decisions/trusted-lists/0001-trusted-lists-from-taggings.md
# --------------------------------------------------------------------------


class NostrTagElement(Base):
    """A kind-39999 *tag element*: the declaration of a category ("Podcaster").

    Addressable at ``39999:<author_pubkey>:<slug>`` — tags with the same slug by
    different authors are DISTINCT elements, so the natural key is the pair, not
    the slug. ``event_id`` is carried because taggings reference the element by
    event id (`e` tag), which is how the deployed publishers write them.
    """

    __tablename__ = "nostr_tag_element"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    author_pubkey: Mapped[str] = mapped_column(String(64), nullable=False)
    slug: Mapped[str] = mapped_column(String, nullable=False)
    name: Mapped[str] = mapped_column(String, nullable=False, server_default="")
    description: Mapped[str] = mapped_column(String, nullable=False, server_default="")
    # Event's own created_at (unix seconds), NOT ingest time — replaceability is
    # decided on the event clock so out-of-order delivery can't regress a row.
    created_at_unix: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (
        # The addressable coordinate. A newer event at the same coordinate
        # replaces the row (latest-wins on created_at_unix).
        UniqueConstraint(
            "author_pubkey", "slug", name="uq_nostr_tag_element_coordinate"
        ),
    )


class NostrUserTagging(Base):
    """A kind-39999 *tagging*: an assertion that ``target_pubkey`` holds a tag.

    Replaceable on (asserter, d-tag): the deterministic ``d`` gives each asserter
    exactly one live stance per (target, tag), including flips between apply and
    dispute. Enforced at write time so reads are plain aggregates.
    """

    __tablename__ = "nostr_user_tagging"
    asserter_pubkey: Mapped[str] = mapped_column(String(64), primary_key=True)
    d_tag: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    target_pubkey: Mapped[str] = mapped_column(String(64), nullable=False)
    # The referenced tag element's event id (the `e` tag). Not an FK: taggings
    # legitimately arrive before the element they reference, and a dangling
    # reference is dropped at read time rather than rejected at write time.
    tag_event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    polarity: Mapped[float] = mapped_column(Float, nullable=False, server_default="1")
    created_at_unix: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (
        Index("ix_nostr_user_tagging_tag_event_id", "tag_event_id"),
        Index("ix_nostr_user_tagging_target", "target_pubkey"),
    )


class NostrTaggingHeader(Base):
    """A kind-39999 *tagging header*: the per-Tag descriptor event taggings
    point at (ADR `trusted-lists/0002` D6).

    Addressable at ``39999:<author_pubkey>:<d_tag>`` and latest-wins on the
    event's own ``created_at``. Names its Tag element by coordinate
    (``tag_author_pubkey`` + ``tag_slug``, from `a`) or by event id
    (``tag_event_id``, from `e`); exactly one of the two is set. Not an FK: a
    header can arrive before its Tag element and is dropped at read time.
    """

    __tablename__ = "nostr_tagging_header"
    author_pubkey: Mapped[str] = mapped_column(String(64), primary_key=True)
    d_tag: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tag_author_pubkey: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tag_slug: Mapped[str | None] = mapped_column(String, nullable=True)
    tag_event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at_unix: Mapped[int] = mapped_column(Integer, nullable=False)


class NostrEventTagging(Base):
    """A kind-39999 *event tagging*: an assertion that an event (by id) or an
    addressable event (by coordinate) holds a Tag (ADR 0002 D6).

    Replaceable on (asserter, d-tag), latest-wins on ``created_at_unix``, as
    ``NostrUserTagging``. ``header_coordinate`` is the descriptor `z`, the
    tagging header's coordinate; the Tag is reached through it at read time.
    """

    __tablename__ = "nostr_event_tagging"
    asserter_pubkey: Mapped[str] = mapped_column(String(64), primary_key=True)
    d_tag: Mapped[str] = mapped_column(String, primary_key=True)
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    # An event id (slot "e") or a `<kind>:<pubkey>:<d>` coordinate (slot "a").
    target: Mapped[str] = mapped_column(String, nullable=False)
    target_slot: Mapped[str] = mapped_column(String(1), nullable=False)
    target_relay: Mapped[str | None] = mapped_column(String, nullable=True)
    header_coordinate: Mapped[str] = mapped_column(String, nullable=False)
    polarity: Mapped[float] = mapped_column(Float, nullable=False, server_default="1")
    created_at_unix: Mapped[int] = mapped_column(Integer, nullable=False)
    __table_args__ = (Index("ix_nostr_event_tagging_header", "header_coordinate"),)


class NostrTaggedEvent(Base):
    """What a lookup by event id learned about a tagged event, or about a
    kind-9998 DList header named by id (ADR 0002 D6).

    Cached forever: an event id names one immutable event. Nothing named by
    coordinate is stored here; those are fetched fresh each run.
    """

    __tablename__ = "nostr_tagged_event"
    event_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[int] = mapped_column(Integer, nullable=False)
    pubkey: Mapped[str] = mapped_column(String(64), nullable=False)
    # The `d` of an addressable event, so its coordinate can be formed.
    d_tag: Mapped[str | None] = mapped_column(String, nullable=True)
    # Every `z` value, for a DList item's header(s).
    z_values: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    # The `names` tag's values, for a DList header's title.
    names: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )


class ShortUrl(TimestampMixin, Base):
    """A share link: a short code for an entity `(kind, entity_key)`.

    See docs/adr/0002-short-links-in-postgres.md.
    """

    __tablename__ = "short_url"
    id: Mapped[int] = mapped_column(primary_key=True)
    # Variable-length on purpose: the generated length may change.
    short_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    kind: Mapped[EntityKind] = mapped_column(String(16), nullable=False)
    entity_key: Mapped[str] = mapped_column(String(512), nullable=False)
    # First mint wins; never rewritten.
    relays: Mapped[list] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )

    # short_code needs no explicit Index: unique=True already creates one.
    __table_args__ = (
        UniqueConstraint("kind", "entity_key", name="uq_short_url_kind_entity_key"),
    )


class PasskeyVault(TimestampMixin, Base):
    """A passkey-locked copy of a user's key, for signing in on a new device.

    One row per passkey. ``blob`` is ciphertext the server cannot open: its key
    is derived from the passkey's PRF output, which never leaves the browser.
    See docs/adr/0005-passkey-vault.md.
    """

    __tablename__ = "passkey_vault"
    # sha256 of the raw credential id, hex: a fixed-width key for any id length.
    credential_id_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    # The raw id, base64url: public, and what a client lists in excludeCredentials
    # so a new passkey can't silently replace one made on another device.
    credential_id: Mapped[str] = mapped_column(String(1024), nullable=False)
    pubkey: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # SPKI DER, base64url, as the browser's getPublicKey() returned it.
    credential_public_key: Mapped[str] = mapped_column(Text, nullable=False)
    alg: Mapped[int] = mapped_column(Integer, nullable=False)
    blob: Mapped[str] = mapped_column(Text, nullable=False)
    label: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sign_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default=text("0")
    )
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SupportTicket(TimestampMixin, Base):
    __tablename__ = "support_ticket"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    pubkey: Mapped[str] = mapped_column(String(64), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default=SupportTicketStatus.OPEN.value
    )
    notify_email: Mapped[str | None] = mapped_column(String(320), nullable=True)
    # none_as_null: None must be SQL NULL, or the expiry sweep's IS NOT NULL never settles.
    diagnostics: Mapped[dict | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    # Stored, not derived: the ORDER BY key of both ticket lists.
    last_message_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    last_message_author: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default=SupportAuthor.USER.value
    )
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    __table_args__ = (
        Index(
            "ix_support_ticket_pubkey_last_message_at",
            "pubkey",
            text("last_message_at DESC"),
        ),
        Index("ix_support_ticket_last_message_at", text("last_message_at DESC")),
    )


class SupportMessage(Base):
    """Append-only, so no TimestampMixin (the GrapeRankPresetHistory precedent)."""

    __tablename__ = "support_message"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("support_ticket.id", ondelete="CASCADE"), nullable=False
    )
    author: Mapped[str] = mapped_column(String(16), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    # Which human wrote it; internal only — the wire carries `author`.
    actor_pubkey: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    __table_args__ = (Index("ix_support_message_ticket_id_id", "ticket_id", "id"),)


class SupportEvent(Base):
    __tablename__ = "support_event"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[int] = mapped_column(
        ForeignKey("support_ticket.id", ondelete="CASCADE"), nullable=False
    )
    type: Mapped[str] = mapped_column(String(32), nullable=False)
    # `by` on the wire; `by` is reserved in PostgreSQL.
    actor: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_pubkey: Mapped[str | None] = mapped_column(String(64), nullable=True)
    at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now()
    )
    __table_args__ = (Index("ix_support_event_ticket_id_id", "ticket_id", "id"),)


class McpClient(TimestampMixin, Base):
    """An MCP client that registered itself (RFC 7591), public: no secret.

    Clients known by a metadata document (CIMD: an https `client_id`) are never
    stored; their document is fetched and cached in Redis. ADR public-mcp/0001.
    """

    __tablename__ = "mcp_client"
    # The unused-registration cap counts only what the sweep hasn't reached
    # (`count_unused_mcp_clients_on_db`): a range on this.
    __table_args__ = (Index("ix_mcp_client_created_at", "created_at"),)
    client_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    client_name: Mapped[str] = mapped_column(String(100), nullable=False)
    client_uri: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    logo_uri: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # Exact strings, compared exactly (a loopback one on any port, RFC 8252).
    redirect_uris: Mapped[list] = mapped_column(JSONB, nullable=False)


class McpGrant(TimestampMixin, Base):
    """One person's consent to one MCP client: the refresh-token chain behind
    its access tokens. Only token hashes are stored. Ended, never deleted while
    young, so a reused refresh token still finds the grant it ends."""

    __tablename__ = "mcp_grant"
    __table_args__ = (
        Index(
            "ix_mcp_grant_retired_refresh_hashes",
            "retired_refresh_hashes",
            postgresql_using="gin",
        ),
    )
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    pubkey: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    # A registered client's id, or a metadata document's https URL.
    client_id: Mapped[str] = mapped_column(String(2048), nullable=False, index=True)
    client_name: Mapped[str] = mapped_column(String(100), nullable=False)
    client_uri: Mapped[str | None] = mapped_column(String(2048), nullable=True)
    # The callback the person approved: Connected apps shows its kind and host.
    redirect_uri: Mapped[str] = mapped_column(String(2048), nullable=False)
    # sha256 (hex) of the live refresh token, and of the one it replaced: a
    # replaced token presented again ends the grant, unless it is the first
    # retry within MCP_REFRESH_REUSE_GRACE_SECONDS of `refresh_rotated_at`.
    refresh_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    prev_refresh_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    refresh_rotated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # The second live token that one retry within the grace minted (ADR D15):
    # the first of it and `refresh_hash` to be used wins, and the other is
    # retired. At most one per rotation.
    sibling_refresh_hash: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True
    )
    # Every token a sibling's race invalidated: presented, it ends the grant.
    # Kept until it is older than the refresh-token lifetime (it could no
    # longer refresh anything), then forgotten at the next rotation. At most
    # MAX_RETIRED_REFRESH_TOKENS within one lifetime (ADR D15).
    retired_refresh_hashes: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, default=list, server_default="{}"
    )
    # When each of `retired_refresh_hashes` was retired, in the same order.
    retired_refresh_times: Mapped[list[datetime]] = mapped_column(
        ARRAY(DateTime), nullable=False, default=list, server_default="{}"
    )
    refresh_expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    # The person's session version when they allowed it; a bump ends the grant.
    session_version: Mapped[int] = mapped_column(Integer, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)


class AiUsageStatus(enum.Enum):
    """Where an AI gateway call ended. IN_FLIGHT until it is settled."""

    IN_FLIGHT = "in_flight"
    ANSWERED = "answered"
    CUT_SHORT = "cut_short"
    DROPPED = "dropped"
    LEFT = "left"
    FAILED = "failed"
    REFUSED_UPSTREAM = "refused_upstream"
    UNREACHABLE = "unreachable"


class AiAdmission(enum.Enum):
    """Why a call was let through the reader's quota."""

    UNCAPPED = "uncapped"
    UNDER_LIMIT = "under_limit"
    GRACE = "grace"


class AiUsage(Base):
    """One call through the AI gateway, charged to the reader it was for (ADR
    ai-gateway/0001 D5). Written `in_flight` with a reservation before SoundAI
    is called, then settled once with what it cost. A reader is a pubkey, with
    or without a `brainstorm_nsec` row: no foreign key."""

    __tablename__ = "ai_usage"
    __table_args__ = (Index("ix_ai_usage_pubkey_started_at", "pubkey", "started_at"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    pubkey: Mapped[str] = mapped_column(String(64), nullable=False)
    # The caller key's name (AI_GATEWAY_CALLER_KEYS), never the key; `reader`
    # for a signed-in reader's own call (ADR ai-gateway/0002).
    caller: Mapped[str] = mapped_column(String(32), nullable=False)
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    admission: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    # What an in-flight call counts for: max_tokens + the prompt's estimate.
    reserved_tokens: Mapped[int] = mapped_column(Integer, nullable=False)
    # As SoundAI reported them; null when it didn't.
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # What the call counts for once settled; null while in flight.
    charged_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # True when charged_tokens is an estimate (no usage reported, or cut short).
    estimated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false", default=False
    )
    upstream_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
