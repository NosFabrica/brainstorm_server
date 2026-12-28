from datetime import datetime
from typing import Annotated, Any, Generic, Literal, TypeVar

from fastapi_pagination import Page
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    computed_field,
    model_validator,
)

from app.core.flash import SettableStatus, is_whole_day_boundary
from app.schemas.error_codes import ErrorCode
from app.utils.shorturl_entities import EntityKind


def _instant_wire_format(value: datetime | None) -> str | None:
    # Stored naive UTC; without an explicit Z, `new Date()` in the browser reads
    # it as local time and shifts it by the viewer's offset.
    return None if value is None else value.isoformat() + "Z"


def _billing_date_wire_format(value: datetime | None) -> str | None:
    """A stored billing date, in the shape Flash named it.

    A boundary Flash gave as a bare date goes back out as that date — there is
    no time to localise, and localising the whole-day value we stood in for it
    can only move the day. Anything carrying a real time is an instant. The
    stored value is the only record of the shape, so a genuine instant landing
    exactly on a day boundary reads as a date: it costs a rendering, never a
    grant, and it stops happening as Flash moves to instants.
    """
    if value is not None and is_whole_day_boundary(value):
        return value.date().isoformat()
    return _instant_wire_format(value)


# Our own timestamps (naive UTC in the DB) go out as instants; Flash's billing
# dates go out in the shape Flash named them. Annotate the field, no serializer.
Instant = Annotated[
    datetime | None, PlainSerializer(_instant_wire_format, return_type=str | None)
]
BillingDate = Annotated[
    datetime | None,
    PlainSerializer(_billing_date_wire_format, return_type=str | None),
]


#################

# Specific data #

#################


class AuthSuccessfulToken(BaseModel):
    token: str


class FollowListIngestResult(BaseModel):
    followCount: int


##########################

# Business specific data #

##########################


class CreatedAndUpdatedAtModel(BaseModel):
    created_at: datetime
    updated_at: datetime


# Outcomes caused by the user's own graph, not a fault on our side.
WARNING_ERROR_CODES = frozenset(
    {ErrorCode.NO_ELIGIBLE_USERS, ErrorCode.COMPROMISED_OBSERVER}
)


class GrapeRankError(BaseModel):
    code: ErrorCode
    message: str | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def severity(self) -> Literal["warning", "error"]:
        return "warning" if self.code in WARNING_ERROR_CODES else "error"

    @model_validator(mode="before")
    @classmethod
    def bucket_unknown_code(cls, data):
        if isinstance(data, dict):
            raw_code = data.get("code")
            if (
                isinstance(raw_code, str)
                and raw_code not in ErrorCode._value2member_map_
            ):
                existing = data.get("message")
                data = {
                    **data,
                    "code": ErrorCode.UNKNOWN.value,
                    "message": f"{existing} ({raw_code})" if existing else None,
                }
        return data


class BrainstormRequestInstance(CreatedAndUpdatedAtModel):
    private_id: int
    status: str
    ta_status: str | None
    internal_publication_status: str | None
    count_values: str | None
    password: str
    algorithm: str
    algorithm_revision: int | None = None
    parameters: str
    how_many_others_with_priority: int
    pubkey: str | None
    trigger_source: str | None = None
    graperank_preset_used: str | None = None
    graperank_params: dict | None = None
    error: GrapeRankError | None = None


class SchedulerStats(BaseModel):
    throughput_per_day: float
    demand_per_day: float
    median_publish_seconds: float | None
    lane_depths: dict[str, int]
    tier_slip_seconds: dict[str, float]
    # True while failed publishes hold scheduled admission to one probe run.
    publishing_paused: bool = False


class AdminStats(BaseModel):
    total_users: int | None
    scored_users: int
    sp_adopters: int | None
    total_reports: int | None
    queue_depth: int


class AdminUserListItem(BaseModel):
    pubkey: str
    ta_pubkey: str | None
    times_calculated: int
    last_triggered: datetime
    last_updated: datetime
    latest_status: str | None
    latest_ta_status: str | None
    latest_algorithm: str | None
    scheduling_id: int | None
    scheduling_name: str
    signup_client: str | None
    last_client: str | None


class AdminLoginClient(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    client: str | None
    client_tag: str | None
    origin_host: str | None
    login_count: int
    first_seen: datetime
    last_seen: datetime


class RelayAudit(BaseModel):
    observer: str
    signer: str
    expected: int  # observees at or above the publish cutoff in Neo4j
    published: int  # size of last_published: TAs we recorded as sent
    baseline_drift: int  # observees in exactly one of expected / last_published
    on_relay: int  # the signer's kind-30382s on the relay
    missing: int  # expected observees with no TA on the relay
    orphans: int  # TAs on the relay for observees that aren't expected
    exact: bool  # False: a too-dense second was sampled; missing/orphans are estimates
    needs_resync: bool


class AdminUserDetail(BaseModel):
    pubkey: str
    scheduling_id: int | None
    scheduling_name: str


class SchedulingItem(BaseModel):
    id: int
    name: str
    schedule_interval_seconds: int
    priority: int
    enabled: bool
    is_default: bool
    is_public: bool
    support_included: bool
    score_tuning_included: bool
    manual_quota_limit: int
    manual_quota_window_seconds: int
    # The AI gateway's allowance (ADR ai-gateway/0001 D4): null is uncapped.
    ai_token_limit: int | None
    ai_token_window_seconds: int

    model_config = {"from_attributes": True}


class SchedulingUserItem(BaseModel):
    pubkey: str
    last_time_published_graperank: datetime | None


class BrainstormPubkeyInstance(CreatedAndUpdatedAtModel):
    global_pubkey: str
    brainstorm_pubkey: str
    triggered_graperank: BrainstormRequestInstance | None


class UserConnection(BaseModel):
    pubkey: str
    influence: float | None = None
    trusted_reporters: int | None = None


class UserGraphData(BaseModel):
    followed_by: list[UserConnection]
    following: list[UserConnection]
    muted_by: list[UserConnection]
    muting: list[UserConnection]
    reported_by: list[UserConnection]
    reporting: list[UserConnection]
    influence: float | None


class UserHistoryInstance(CreatedAndUpdatedAtModel):
    pubkey: str
    ta_pubkey: str
    last_time_calculated_graperank: datetime | None
    last_time_triggered_graperank: datetime | None


class OwnUserData(BaseModel):
    graph: UserGraphData
    history: UserHistoryInstance


class UserConnectionCounts(BaseModel):
    followed_by: int
    following: int
    muted_by: int
    muting: int
    reported_by: int
    reporting: int


class UserOverviewData(BaseModel):
    pubkey: str
    influence: float | None
    # The subject's own bucket under the observer's saved preset, against the
    # follower cutoff. Names are `ConnectionTierCounts`'; verified is any banded
    # tier, so there's no separate flag.
    tier: str | None = None
    flagged_by_observer: bool
    # None when the caller asked for it to be left out.
    flagged_count: int | None
    counts: UserConnectionCounts
    # The subject's key is marked compromised (`/compromised/{pubkey}` has the
    # proof and successor). From an in-process cache, at most 30 s behind.
    compromised: bool = False


class TrustSignal(BaseModel):
    """What a list surface draws per subject, on `/overview`'s line."""

    pubkey: str
    influence: float | None
    verified: bool
    flagged: bool


class TrustSignalsData(BaseModel):
    results: list[TrustSignal]


class ConnectionTierCounts(BaseModel):
    """Bucket names match the GR result writer's `count_values` keys
    (message_queue_consumer.py) so a single mental model applies across
    /stats, /connections?tier=…, and the GR per-hop count_values."""

    high: int
    medium_high: int
    medium: int
    medium_low: int
    low: int
    low_and_reported_by_2_or_more_trusted_pubkeys: int


class ConnectionStats(BaseModel):
    total: int
    verified: int
    tier_counts: ConnectionTierCounts


class UserConnectionItem(BaseModel):
    pubkey: str
    influence: float | None = None
    trusted_reporters: int | None = None
    # The bucket `/stats` counted this row in, so a client renders the server's
    # verdict rather than deriving its own from a threshold. Same fallthrough
    # `/stats` and `?tier=` use. NB not the same question as `verified_only`,
    # which filters on the section's own cutoff (muter/reporter, not follower).
    tier: str | None = None


class PaginatedUserConnections(BaseModel):
    items: list[UserConnectionItem]
    next_cursor: str | None = None
    # Total count of items matching the current filter, independent of cursor.
    # Lets the client render a stable pager total ("page N of M") from page 1
    # rather than rederiving as more pages stream in. Opt-in: `None` unless the
    # request passed `with_total=true` (the count is a second graph scan).
    total: int | None = None


class UserSectionsStats(BaseModel):
    followed_by: ConnectionStats
    following: ConnectionStats
    muted_by: ConnectionStats
    muting: ConnectionStats
    reported_by: ConnectionStats
    reporting: ConnectionStats


class BillingSubscriptionItem(BaseModel):
    """One subscriber, with the two questions kept apart: `flash_status` is what
    Flash says we are charging them, `scheduling_name` is what the scheduler
    actually gives them. Disagreement between them is the bug."""

    pubkey: str
    flash_status: str
    # Flash's own id, so an operator can deep-link into the vault rather than
    # reading our copy of what it says.
    flash_subscription_id: str | None = None
    # The billing dates as Flash reports them. next_billing_date is what
    # answers "when is this person charged again" — without it an operator
    # cannot tell a renewal that is due from one that has silently stopped.
    current_period_start: BillingDate = None
    current_period_end: BillingDate = None
    next_billing_date: BillingDate = None
    # Set means this subscription ends then, however `flash_status` reads —
    # under the account's end-of-period policy a cancelled subscriber stays
    # `active` until the date lands, so the column is the only thing that
    # separates "renews then" from "ends then".
    cancel_effective_date: BillingDate = None
    last_synced_at: Instant = None
    last_sync_error: str | None = None
    granted_scheduling_id: int | None = None
    granted_scheduling_name: str | None = None
    scheduling_id: int | None = None
    scheduling_name: str | None = None
    scheduling_source: str
    billing_blocked: bool

    model_config = ConfigDict(from_attributes=True)


# Divergence rows, one model per section so the API documents what each carries.
class PolicyMismatchRow(BaseModel):
    pubkey: str
    flash_status: str
    granted_scheduling_id: int | None
    scheduling_id: int | None
    scheduling_source: str


class StaleSyncRow(BaseModel):
    pubkey: str
    flash_status: str
    last_synced_at: Instant


class FailingSyncRow(BaseModel):
    pubkey: str
    last_sync_error: str | None
    last_synced_at: Instant


class UnresolvedSignupRow(BaseModel):
    id: int
    event: str
    created_at: Instant
    process_error: str | None
    flash_subscription_id: str | None


class UnmappedPlanRow(UnresolvedSignupRow):
    external_ref: str | None
    flash_service_id: str | None
    flash_plan_id: str | None


class UnrecognisedStatusRow(BaseModel):
    flash_status: str
    subscribers: int


class ExhaustedEventRow(BaseModel):
    id: int
    event: str
    attempts: int
    process_error: str | None


class AbandonedCheckoutRow(BaseModel):
    pubkey: str
    flash_subscription_id: str | None
    sync_error_since: Instant


class RetiredPlanSubscriberRow(BaseModel):
    pubkey: str
    flash_subscription_id: str | None
    flash_status: str
    billing_plan_id: int | None
    granted_scheduling_id: int | None


RowT = TypeVar("RowT", bound=BaseModel)


class DivergenceSection(BaseModel, Generic[RowT]):
    """One kind of disagreement. `truncated` is explicit because a capped list
    that looks complete is worse than one that admits it isn't."""

    count: int
    truncated: bool
    rows: list[RowT]


class DivergenceReportView(BaseModel):
    """Everything nobody has settled, one named section per kind. Keys are
    spelled out here so a renamed field cannot quietly rename a JSON key."""

    policy_mismatch: DivergenceSection[PolicyMismatchRow]
    admin_overrides: DivergenceSection[PolicyMismatchRow]
    stale_syncs: DivergenceSection[StaleSyncRow]
    failing_syncs: DivergenceSection[FailingSyncRow]
    unresolved_signups: DivergenceSection[UnresolvedSignupRow]
    unmapped_plans: DivergenceSection[UnmappedPlanRow]
    unrecognised_statuses: DivergenceSection[UnrecognisedStatusRow]
    exhausted_events: DivergenceSection[ExhaustedEventRow]
    abandoned_checkouts: DivergenceSection[AbandonedCheckoutRow]
    retired_plan_subscribers: DivergenceSection[RetiredPlanSubscriberRow]


class SubscriptionPolicyView(BaseModel):
    """What the subscriber receives. This is their tier — there is no string.

    `is_default` is what "free" used to mean: the policy everyone holds without
    buying anything. The client compares nothing against a known name.
    """

    id: int
    name: str
    schedule_interval_seconds: int
    is_default: bool

    model_config = ConfigDict(from_attributes=True)


class SubscriptionPlanView(BaseModel):
    """Which plan this person bought, priced as they bought it.

    Which one is read through their billing row rather than looked up by
    policy: two plans can sell one policy, and quoting the wrong one quotes a
    price they are not charged. The price itself is the snapshot Flash recorded
    at signup, not the plan's current listing — repricing a plan must not
    rewrite what everyone already on it is told they pay. All three price
    fields are null when Flash recorded no snapshot; a page that cannot say the
    price must not therefore say the wrong one.

    `is_active` stays ours: false is how the UI tells them their plan is no
    longer offered, which is a decision Flash knows nothing about.

    No plan name: what a subscriber is shown is the POLICY they hold, which is
    what they actually receive. Carrying Flash's name here with nothing
    rendering it would be a field waiting for someone to invent a use for.

    `plan_id` is the exception, and it is an identifier rather than copy: it is
    the only way the pricing page can mark the row they actually bought when
    two plans grant one policy. Matched against `BillingPlanView.plan_id`,
    never interpreted.
    """

    plan_id: str
    amount_minor: int | None
    currency: str | None
    billing_interval: str | None
    is_active: bool


class SubscriptionView(BaseModel):
    """What the UI shows a signed-in user. Every field always present.

    No tier string and no `rail`: Flash's subscription object carries no
    payment-method field, and a permanently-null one reads as "unknown yet"
    rather than "unknowable". All three dates come straight off the row —
    nothing here is derived by date arithmetic.
    """

    # Null only on an instance with no scheduling policies at all, which is a
    # broken install rather than a state to render.
    policy: SubscriptionPolicyView | None
    plan: SubscriptionPlanView | None
    status: str
    current_period_start: BillingDate
    current_period_end: BillingDate
    next_billing_date: BillingDate
    # Set once the subscriber has cancelled but the paid period is still
    # running. Flash reports that state as `active` with a date, so status
    # alone cannot distinguish "renews on the 1st" from "ends on the 1st" —
    # they are still entitled either way, which is why this is a field rather
    # than a status.
    cancel_effective_date: BillingDate
    manage_url: str | None


# What a refresh found out about the id the checkout return handed over.
# `verified`: Flash confirms it carries the caller's reference. `mismatch`: it
# exists but names someone else, or nobody. `unknown`: Flash has no such
# subscription. `not_given`: a `pending` return, read by reference instead.
# `unavailable`: Flash could not be asked; the view is what we already held.
SubscriptionVerification = Literal[
    "verified", "mismatch", "unknown", "not_given", "unavailable"
]


class RefreshedSubscriptionView(SubscriptionView):
    verification: SubscriptionVerification


class BillingPlanView(BaseModel):
    """One row of the pricing picker, rendered in the order it is returned.

    Two sources, and the split is the whole design. `policy_*` and `is_default`
    are ours — what buying this actually gets you, off the live `scheduling`
    row, so the page cannot advertise a cadence the scheduler is not running.
    Everything else is Flash's answer about the plan, so nothing here is a
    transcription anybody has to keep correct.

    Grouping key is `policy_id` and paid-vs-free is `is_default` — no
    vocabulary the client has to recognise. `checkout_url` is complete except
    `ref`, which the client appends; null on a row nobody can buy.
    """

    policy_id: int
    policy_name: str
    schedule_interval_seconds: int
    is_default: bool
    # Flash's plan id — how a subscriber's own row is told from the other plan
    # on the same policy. Same value in every environment, and matched against
    # `SubscriptionPlanView.plan_id` rather than recognised.
    plan_id: str | None
    # Null on the free row: nothing sells it, so there is no Flash plan to name
    # it, price it or say how often it charges.
    plan_name: str | None
    description: str | None
    amount_minor: int
    currency: str
    # Flash's own word — `daily`/`weekly`/`monthly`/`yearly`/`one_off` today.
    # Formatted by the client, never matched: their set can grow, and a period
    # we did not recognise must not take a purchasable plan off the page.
    billing_interval: str | None
    checkout_url: str | None
    features: list[str] | None
    not_included: list[str] | None


class BillingPlansData(BaseModel):
    plans: list[BillingPlanView]


# The plan editor's two pickers: what Flash holds, read live, so an operator
# chooses a service and a plan rather than typing ids.
class FlashServiceItem(BaseModel):
    id: str
    name: str
    description: str | None
    signup_url: str | None


class FlashServicesData(BaseModel):
    services: list[FlashServiceItem]


class FlashPlanItem(BaseModel):
    """One plan as Flash offers it. `mapping_id` is set when a `billing_plan`
    row already maps it, so the picker can show it as taken."""

    id: str
    service_id: str
    name: str
    description: str | None
    amount_minor: int | None
    currency: str
    billing_interval: str | None
    status: str
    sort_order: int
    signup_url: str | None
    mapping_id: int | None


class FlashServicePlansData(BaseModel):
    service_id: str
    plans: list[FlashPlanItem]


class BillingPlanItem(CreatedAndUpdatedAtModel):
    """One plan mapping, as an operator sees it. Ids only — no secrets live here.

    Two decisions and nothing else, because two decisions is all a mapping is:
    which Flash plan grants which scheduling policy, and whether we sell it.
    Price, name, period, ordering and copy are read from Flash and were never
    ours to correct.
    """

    id: int
    flash_service_id: str
    flash_plan_id: str
    scheduling_id: int
    is_active: bool

    model_config = ConfigDict(from_attributes=True)


class CreateBillingPlanBody(BaseModel):
    # Extras refused, not ignored: a client still sending a price would
    # otherwise be told the mapping was created exactly as it asked.
    model_config = ConfigDict(extra="forbid")

    flash_service_id: str
    flash_plan_id: str
    scheduling_id: int
    is_active: bool = True


class UpdateBillingPlanBody(BaseModel):
    """Partial update; only the fields actually sent change.

    Dumped with `exclude_unset`, not `exclude_none`, so an explicit null is
    told apart from a field the form never touched.

    The Flash ids are accepted here but refused by the service once anyone has
    bought the mapping: a typo in a row nobody ever sold is a one-field fix,
    while rewriting the ids under a subscriber would retroactively change what
    they bought.
    """

    # See CreateBillingPlanBody: a price sent here is refused, not dropped.
    model_config = ConfigDict(extra="forbid")

    flash_service_id: str | None = Field(default=None, min_length=1)
    flash_plan_id: str | None = Field(default=None, min_length=1)
    scheduling_id: int | None = None
    is_active: bool | None = None

    @model_validator(mode="after")
    def _flash_ids_are_never_cleared(self) -> "UpdateBillingPlanBody":
        # `None` is the "not sent" default for every field here, so an explicit
        # null on a NOT NULL column has to be caught before `exclude_unset`
        # turns it into a write.
        for field in ("flash_service_id", "flash_plan_id"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be cleared")
        return self


class BillingBlockOutcome(BaseModel):
    pubkey: str
    blocked: bool
    revoked: bool


class CancelSubscriptionBody(BaseModel):
    """Why an operator cancelled, in their words. Optional, and passed to Flash
    verbatim so their record says the same thing ours does."""

    reason: str | None = Field(default=None, max_length=500)


class SetSubscriptionStatusBody(BaseModel):
    """Pause, or put back. Cancellation is its own endpoint, because it carries a
    reason, an effective date, and consequences a pause does not."""

    status: SettableStatus


class BillingSubscriptionActionOutcome(BaseModel):
    """What Flash did, beside what we then did about it.

    `flash_status` is Flash's own answer after the write; `applied`/`reason` are
    the entitlement re-read that followed. Kept apart for the same reason the
    roster keeps its two columns apart.
    """

    pubkey: str
    subscription_id: str
    flash_status: str
    cancel_effective_date: BillingDate = None
    # The field to read after a cancellation, never `flash_status` — see
    # `flash.cancel_subscription` for why the status stays `active`.
    cancellation_scheduled: bool
    applied: bool
    # An `EntitlementReason`, or `reread_failed` when the write landed in Flash
    # and the re-read that follows it did not.
    reason: str

    model_config = ConfigDict(from_attributes=True)


class AttributeUnresolvedBody(BaseModel):
    """Who a signup that named nobody actually belongs to."""

    pubkey: str = Field(min_length=64, max_length=64, pattern=r"^[0-9a-f]{64}$")


class UnresolvedResolutionOutcome(BaseModel):
    subscription_id: str
    # `attributed` or `dismissed` — the same vocabulary the event row now carries.
    resolution: str
    pubkey: str | None
    # Whether a scheduling policy was actually written. False for a dismissal,
    # and for an attribution to a blocked user or onto a lapsed subscription.
    applied: bool
    # The EntitlementReason behind `applied` — see app/routers/CLAUDE.md.
    entitlement_reason: str | None = None
    events_settled: int


###################

# URL shortener   #

###################


class ShortUrlEntity(BaseModel):
    kind: EntityKind
    key: str
    relays: list[str]
    path: str


class CreatedShortUrl(ShortUrlEntity):
    model_config = ConfigDict(populate_by_name=True)

    short_code: str = Field(serialization_alias="shortCode")


class PasskeyVaultEntry(BaseModel):
    """A stored passkey as its owner sees it in Settings — never the blob."""

    model_config = ConfigDict(populate_by_name=True)

    credential_id_hash: str = Field(serialization_alias="credentialIdHash")
    credential_id: str = Field(serialization_alias="credentialId")
    label: str | None
    created_at: Instant = Field(serialization_alias="createdAt")
    last_used_at: Instant = Field(serialization_alias="lastUsedAt")


class PasskeyVaultBlob(BaseModel):
    blob: str


class PasskeyVaultChallenge(BaseModel):
    challenge: str


class SupportTicketItem(BaseModel):
    id: int
    subject: str
    category: str
    status: str
    created_at: datetime
    last_message_at: datetime
    last_message_author: str
    closed_at: datetime | None

    model_config = ConfigDict(from_attributes=True)


class SupportState(BaseModel):
    # Named for the Policy column, not a permission: a user at the open-ticket
    # cap is still included and still cannot file. Whitelisted admins read true.
    support_included: bool
    tickets: Page[SupportTicketItem]


class SupportMessageItem(BaseModel):
    id: int
    # The coarse "user" / "support"; which human replied stays internal.
    author: str
    body: str
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class SupportEventItem(BaseModel):
    type: str
    at: datetime
    # `actor` in the column: `by` is reserved in PostgreSQL.
    by: str


class SupportRequester(BaseModel):
    pubkey: str
    notify_email: str | None


class AdminSupportTicketItem(SupportTicketItem):
    """A queue row: the ticket, plus who it is from and where a nudge would go."""

    pubkey: str
    notify_email: str | None


class AdminSupportMessageItem(SupportMessageItem):
    # Which human replied. Admin surfaces only — the user sees `author`.
    actor_pubkey: str | None


class AdminSupportEventItem(SupportEventItem):
    actor_pubkey: str | None


class SupportThread(BaseModel):
    ticket: SupportTicketItem
    messages: list[SupportMessageItem]
    events: list[SupportEventItem]
    diagnostics: dict[str, str] | None
    requester: SupportRequester


class AdminSupportThread(BaseModel):
    ticket: AdminSupportTicketItem
    messages: list[AdminSupportMessageItem]
    events: list[AdminSupportEventItem]
    diagnostics: dict[str, str] | None
    requester: SupportRequester


class AssistantDutyMenuOffer(BaseModel):
    """What the caller's Assistant's Duty Menu offers now (`GET /user/assistantDutyMenu`)."""

    assistant: str
    # `[<Treasure Map key>, <relay>]`, one per duty, in `/setup`'s order.
    rows: list[list[str]]


class AssistantRelayResult(BaseModel):
    """How one relay took an event the Assistant signed."""

    url: str
    ok: bool
    message: str | None = None


class PublishedAssistantDutyMenu(BaseModel):
    """The menu the Assistant signed, and how each relay took it."""

    # The signed kind-39999 event, as relays received it.
    event: dict[str, Any]
    relays: list[AssistantRelayResult]


# The Assistant's AI keys (its NIP-FA list). camelCase, as Brainstorm-UI reads it.


class AssistantAgentKeys(BaseModel):
    """`GET /user/assistantAgentKeys`: the Assistant's list, re-encrypted to its
    owner. All null when the Assistant has no kind 12000 yet."""

    model_config = ConfigDict(populate_by_name=True)

    assistant: str
    # NIP-44 v2, Assistant -> owner on record, of the list's private tag array.
    ciphertext: str | None
    created_at: int | None = Field(serialization_alias="createdAt")
    # The version's event id: what the POST takes back as `previousId`.
    id: str | None = None


class PublishedAssistantAgentKeys(BaseModel):
    """`POST /user/assistantAgentKeys`: the version signed, and how each relay took it."""

    model_config = ConfigDict(populate_by_name=True)

    created_at: int = Field(serialization_alias="createdAt")
    # The new version's event id: the next POST's `previousId`.
    id: str
    relays: list[AssistantRelayResult]


# Your Assistant's Dictionary (ADR assistant-dictionary/0001 D6). Brainstorm-UI's
# `services/api/users.ts` `AssistantConceptResult` reads it.


class AssistantConceptResult(BaseModel):
    """What happened to one concept: added, removed, left alone, or why not."""

    # The community header's coordinate, as the request named it.
    community: str
    # The Assistant's copy, `39998:<assistant>:<d>`; null when not found.
    local: str | None = None
    # The signed event, when one was published.
    event: dict[str, Any] | None = None
    status: Literal[
        "published",
        "updated",
        "unchanged",
        "withdrawn",
        "conflict",
        "not_found",
        "failed",
    ]
    # A sentence, for conflict, not_found and failed.
    error: str | None = None
    # How each relay took this concept's event; empty when nothing was sent.
    relays: list[AssistantRelayResult] = Field(default_factory=list)


class AssistantDictionaryResult(BaseModel):
    """A press on the caller's Assistant's Dictionary: one result per concept."""

    assistant: str
    concepts: list[AssistantConceptResult]


# Your Assistant's Treasure Map. camelCase, as Brainstorm-UI's
# `lib/assistantTreasureMap.ts` reads it.


class TreasureMapDutyLine(BaseModel):
    """One part of one of the caller's Treasure Map entries naming their Assistant."""

    model_config = ConfigDict(populate_by_name=True)

    key: str
    status: Literal["live", "offered", "not-offered", "elsewhere"]
    # Where the offer publishes it; None when it isn't offered here.
    relay: str | None
    # Why an offered part isn't live.
    reason: str | None
    # `upkeep-stopped`'s last publish, in seconds.
    last_landed_at: int | None = Field(serialization_alias="lastLandedAt")
    # `[key, relay]`, the `shouldSay` entries that list this part: empty unless it's live.
    entries: list[list[str]]


class AssistantTreasureMapCheck(BaseModel):
    """What the caller's Assistant's Treasure Map should list now, and why
    (`GET /user/assistantTreasureMap`)."""

    model_config = ConfigDict(populate_by_name=True)

    assistant: str
    # The remembered choice: list the live duties, or none.
    on: bool
    duties: list[TreasureMapDutyLine]
    # `[key, relay]`, the self-entries it should carry, whether `on` or not.
    should_say: list[list[str]] = Field(serialization_alias="shouldSay")
    # Where a reader looks for a version (§ 9.2): the outbox, the relays
    # `should_say` names, then the caller's hints for the Assistant. A press
    # never connects to the hints.
    relays: list[str]
    # Where the press that keeps the current choice reads the versions, and so
    # the relays its repair reaches, each once, at public URLs: while on, Update
    # now's (the outbox, then the relays `should_say` names); while off, Turn
    # off's (the outbox alone). Today `should_say` names only the TA relay, which
    # the outbox names first, so the two are the same; they differ once a duty
    # can be live at a relay the outbox doesn't name.
    writer_relays: list[str] = Field(serialization_alias="writerRelays")


class PublishedAssistantTreasureMap(BaseModel):
    """What `POST /user/assistantTreasureMap` did: the choice, and the version
    sent, if one was, with how each relay took it."""

    on: bool
    # False when nothing would change and every relay that answered the read
    # holds the newest version: nothing was signed or sent. True when a version
    # was sent: a new one, or a repair, the newest one found sent unchanged to
    # the relays that answered without it, whether or not they took it.
    published: bool
    # The kind-10040 event sent, as relays received it: the one signed now or,
    # for a repair, the newest one found. None when nothing was sent.
    event: dict[str, Any] | None
    relays: list[AssistantRelayResult]


class CompromisedPubkeyItem(BaseModel):
    pubkey: str
    proof_event_id: str
    proof_event: dict[str, Any]
    successor_pubkey: str | None
    successor_event_id: str | None = None
    compromised_since: datetime | None = None
    reason: str | None
    added_by: str | None
    created_at: datetime
    updated_at: datetime
    # When a zeroing was last asked for (PUT); pending until `last_zeroed_at` passes it.
    zero_requested_at: datetime | None = None
    # The last zeroing's outcome.
    last_zeroed_at: datetime | None = None
    last_zero_report: dict[str, Any] | None = None

    model_config = {"from_attributes": True}


class CompromisedStatus(BaseModel):
    """`/compromised`: whether an account is marked compromised, and if so the
    event proving it (whole), the owner's new key once known, and `since`: from
    when the key may have been in someone else's hands, as the admin recorded
    it, or else when it was marked. The admin's note and identity are not public."""

    pubkey: str
    compromised: bool
    since: datetime | None = None
    proof_event_id: str | None = None
    proof_event: dict[str, Any] | None = None
    successor_pubkey: str | None = None
    successor_event_id: str | None = None
    # When this key is a compromised account's successor (its owner's new key):
    # that account's record, so a reader of the new key learns which one it
    # replaces without asking by the old key.
    replaces: "CompromisedStatus | None" = None


class CompromisedStatusesData(BaseModel):
    results: list[CompromisedStatus]


class BlockedPubkeyItem(BaseModel):
    """`/admin/blocked`, admins only."""

    pubkey: str
    case_ref: str | None
    added_by: str | None
    created_at: datetime
    updated_at: datetime
    # As on `CompromisedPubkeyItem`.
    zero_requested_at: datetime | None = None
    last_zeroed_at: datetime | None = None
    last_zero_report: dict[str, Any] | None = None

    model_config = {"from_attributes": True}


class BlockedStatus(BaseModel):
    """`/blocked`: whether our services show an account. Nothing else is public,
    not even when it was blocked."""

    pubkey: str
    blocked: bool


class BlockedStatusesData(BaseModel):
    results: list[BlockedStatus]


class BlockedPrefixesData(BaseModel):
    """The first `prefix_length` hex characters of each blocked pubkey."""

    prefix_length: int
    prefixes: list[str]


class AiUsageSummary(BaseModel):
    """A reader's SoundAI usage in their Policy's rolling window (ADR
    ai-gateway/0001 D7). `resets_at` is set only when they are at or over
    `limit_tokens`, and stays null for a limit of 0, which never resets."""

    used_tokens: int
    limit_tokens: int | None
    window_seconds: int
    # An instant (`Z`), as the browser reads it.
    resets_at: Instant
    # The Policy's name. Not `tier`: that is a GrapeRank band elsewhere.
    policy: str | None


class AiUsageCallItem(BaseModel):
    """One gateway call, as the admin sees it. Never a message's text."""

    id: int
    caller: str
    model: str
    admission: str
    status: str
    reserved_tokens: int
    prompt_tokens: int | None
    completion_tokens: int | None
    charged_tokens: int | None
    estimated: bool
    upstream_status: int | None
    started_at: Instant
    ended_at: Instant

    model_config = {"from_attributes": True}


class AdminAiUsageView(AiUsageSummary):
    pubkey: str
    calls: Page[AiUsageCallItem]
