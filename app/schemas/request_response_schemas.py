from typing import Any

from fastapi import status
from pydantic import BaseModel, ConfigDict, Field

from app.core.score_algorithms import DEFAULT_SCORE_ALGORITHM
from app.schemas.graperank_schemas import (
    BuiltinPresetTemplate,
    GrapeRankPresetParams,
    GrapeRankPresetTemplate,
)
from app.schemas.schemas import (
    AdminLoginClient,
    AdminStats,
    AiUsageSummary,
    AssistantAgentKeys,
    AssistantDictionaryResult,
    AssistantDutyMenuOffer,
    AssistantTreasureMapCheck,
    AuthSuccessfulToken,
    BillingPlansData,
    BlockedPrefixesData,
    BlockedStatusesData,
    BrainstormPubkeyInstance,
    BrainstormRequestInstance,
    CompromisedStatus,
    CompromisedStatusesData,
    CreatedShortUrl,
    FollowListIngestResult,
    OwnUserData,
    PaginatedUserConnections,
    PasskeyVaultBlob,
    PasskeyVaultChallenge,
    PasskeyVaultEntry,
    PublishedAssistantAgentKeys,
    PublishedAssistantDutyMenu,
    PublishedAssistantTreasureMap,
    RefreshedSubscriptionView,
    RelayAudit,
    ShortUrlEntity,
    SubscriptionView,
    SupportMessageItem,
    SupportState,
    SupportThread,
    SupportTicketItem,
    TrustSignalsData,
    UserGraphData,
    UserHistoryInstance,
    UserOverviewData,
    UserSectionsStats,
)
from app.schemas.trusted_list_schemas import TrustedListRunData


class BaseResponseDataSchema(BaseModel):
    code: int
    message: str | None = None
    data: Any


class ErrorDataSchema(BaseModel):
    error_message: str = "Internal Server Error"


class ErrorResponseSchema(BaseResponseDataSchema):
    code: int = status.HTTP_500_INTERNAL_SERVER_ERROR
    details: ErrorDataSchema | None


class SuccessfulResponseDataSchema(BaseResponseDataSchema):
    code: int = 200


# ACTUAL RESPONSES BELLOW


class NostrAuthChallenge(BaseModel):
    challenge: str


class BrainstormRequestResponse(SuccessfulResponseDataSchema):
    data: BrainstormRequestInstance


class BrainstormPubkeyResponse(SuccessfulResponseDataSchema):
    data: BrainstormPubkeyInstance


class NostrAuthChallengeResponse(SuccessfulResponseDataSchema):
    data: NostrAuthChallenge


class SubmitNostrAuthChallengeResponse(SuccessfulResponseDataSchema):
    data: AuthSuccessfulToken


class SubmitFollowListResponse(SuccessfulResponseDataSchema):
    data: FollowListIngestResult


class GetUserDataResponse(SuccessfulResponseDataSchema):
    data: UserGraphData


class GetUserOverviewResponse(SuccessfulResponseDataSchema):
    data: UserOverviewData


class GetTrustSignalsResponse(SuccessfulResponseDataSchema):
    data: TrustSignalsData


class GetUserConnectionsResponse(SuccessfulResponseDataSchema):
    data: PaginatedUserConnections


class GetUserStatsResponse(SuccessfulResponseDataSchema):
    data: UserSectionsStats


class GetUserHistoryResponse(SuccessfulResponseDataSchema):
    data: UserHistoryInstance


class GetOwnUserDataResponse(SuccessfulResponseDataSchema):
    data: OwnUserData


class GetOwnLatestGraperankResponse(SuccessfulResponseDataSchema):
    data: BrainstormRequestInstance | None


class GetSubscriptionResponse(SuccessfulResponseDataSchema):
    data: SubscriptionView


class RefreshSubscriptionResponse(SuccessfulResponseDataSchema):
    data: RefreshedSubscriptionView


class GetBillingPlansResponse(SuccessfulResponseDataSchema):
    data: BillingPlansData


class WhitelistedPubkeys(BaseModel):
    observerPubkey: str
    numPubkeys: int
    pubkeys: list[str]


class GetWhitelistedPubkeysOfObserverResponse(SuccessfulResponseDataSchema):
    data: WhitelistedPubkeys


class PublishAssistantProfileData(BaseModel):
    event_id: str
    assistant_pubkey: str


class PublishAssistantProfileResponse(SuccessfulResponseDataSchema):
    data: PublishAssistantProfileData


class GetAssistantDutyMenuResponse(SuccessfulResponseDataSchema):
    data: AssistantDutyMenuOffer


class PublishAssistantDutyMenuResponse(SuccessfulResponseDataSchema):
    data: PublishedAssistantDutyMenu


class GetAssistantTreasureMapResponse(SuccessfulResponseDataSchema):
    data: AssistantTreasureMapCheck


class PublishAssistantTreasureMapResponse(SuccessfulResponseDataSchema):
    data: PublishedAssistantTreasureMap


class GetAssistantAgentKeysResponse(SuccessfulResponseDataSchema):
    data: AssistantAgentKeys


class PublishAssistantAgentKeysResponse(SuccessfulResponseDataSchema):
    data: PublishedAssistantAgentKeys


class AssistantDictionaryResponse(SuccessfulResponseDataSchema):
    data: AssistantDictionaryResult


class AdminStatsResponse(SuccessfulResponseDataSchema):
    data: AdminStats


class TrustedListRunResponse(SuccessfulResponseDataSchema):
    data: TrustedListRunData


class GrapeRankPreset(BaseModel):
    preset: GrapeRankPresetTemplate


class GrapeRankPresetResponse(SuccessfulResponseDataSchema):
    data: GrapeRankPreset


class GrapeRankPresetItem(BaseModel):
    id: GrapeRankPresetTemplate
    params: GrapeRankPresetParams


class GrapeRankPresetsData(BaseModel):
    presets: list[GrapeRankPresetItem]
    custom: GrapeRankPresetItem | None = None
    # Whether this account's Policy includes score tuning.
    canTune: bool = False
    # The algorithm these presets and the schema belong to: the account's own.
    algorithm: str = DEFAULT_SCORE_ALGORITHM
    # The algorithms this account may pick: name, label, explanation.
    algorithms: list[dict[str, str]] = []
    # The Default preset's values: what a custom editor opens on.
    defaults: dict[str, Any] = {}
    # The params as JSON Schema: each one's label, explanation and range.
    paramsSchema: dict[str, Any] = {}


class GrapeRankPresetsResponse(SuccessfulResponseDataSchema):
    data: GrapeRankPresetsData


# Admin-only schemas — typed with BuiltinPresetTemplate so OpenAPI docs don't
# expose CUSTOM as an option on admin endpoints.
class AdminPreset(BaseModel):
    preset: BuiltinPresetTemplate


class AdminPresetResponse(SuccessfulResponseDataSchema):
    data: AdminPreset


class AdminPresetItem(BaseModel):
    id: BuiltinPresetTemplate
    params: GrapeRankPresetParams


class AdminPresetItemResponse(SuccessfulResponseDataSchema):
    data: AdminPresetItem


class AdminPresetHistoryEntry(BaseModel):
    id: int
    presetId: BuiltinPresetTemplate
    params: GrapeRankPresetParams
    changeType: str
    changedBy: str | None
    changedAt: str


class AdminPresetHistoryData(BaseModel):
    entries: list[AdminPresetHistoryEntry]


class AdminPresetHistoryResponse(SuccessfulResponseDataSchema):
    data: AdminPresetHistoryData


class CreateShortUrlResponse(SuccessfulResponseDataSchema):
    data: CreatedShortUrl


class GetShortUrlResponse(SuccessfulResponseDataSchema):
    data: ShortUrlEntity


class ShortestPathData(BaseModel):
    """Payload of GET /shortestPath: the Path network from `from` to `to`, or with
    `only=hops` just `reachable`/`hops` (ADR 0004).

    `from`/`to` are echoed as canonical hex (npub inputs are resolved).
    """

    model_config = ConfigDict(populate_by_name=True)

    from_pubkey: str = Field(serialization_alias="from")
    to_pubkey: str = Field(serialization_alias="to")
    reachable: bool
    hops: int | None
    path_count: int | None = Field(
        serialization_alias="pathCount", description="Null with `only=hops`."
    )
    layers: list[list[str]]
    links: list[list[list[int]]]
    max_hops: int = Field(serialization_alias="maxHops")


class GetShortestPathResponse(SuccessfulResponseDataSchema):
    data: ShortestPathData


class NetworkAlertItem(BaseModel):
    """One flagged pubkey in a network-alert section.

    Carries every trust score the panel needs so the front end doesn't have to
    follow up with /user/{pubkey}/overview per row. Kind-0 profile data is
    deliberately NOT here — the front end already resolves that separately.

    `verifiedReporterCount` and `reporterThreshold` are returned as a pair so
    the UI can explain *why* a row is flagged ("7 verified reports against a
    threshold of 4") rather than restating the rule client-side.
    """

    model_config = ConfigDict(populate_by_name=True)

    pubkey: str
    influence: float | None
    hops: int | None
    verified_follower_count: int = Field(serialization_alias="verifiedFollowerCount")
    verified_muter_count: int = Field(serialization_alias="verifiedMuterCount")
    verified_reporter_count: int = Field(serialization_alias="verifiedReporterCount")
    # The N this row was tested against: 4 + floor(verifiedFollowerCount / 500).
    reporter_threshold: int = Field(serialization_alias="reporterThreshold")


class NetworkAlertsData(BaseModel):
    """Payload of GET /networkAlerts.

    A pubkey qualifying for both sections appears only in `direct_follows` —
    the observer's own follow is the more actionable signal, and duplicating
    the row would double-count one bad actor in the panel.
    """

    model_config = ConfigDict(populate_by_name=True)

    observer_pubkey: str = Field(serialization_alias="observerPubkey")
    direct_follows: list[NetworkAlertItem] = Field(serialization_alias="directFollows")
    extended_network: list[NetworkAlertItem] = Field(
        serialization_alias="extendedNetwork"
    )
    # True when a section hit `limit` and more alerts exist behind it. Lets the
    # panel show "showing first N" instead of implying the list is exhaustive.
    direct_follows_truncated: bool = Field(serialization_alias="directFollowsTruncated")
    extended_network_truncated: bool = Field(
        serialization_alias="extendedNetworkTruncated"
    )


class GetNetworkAlertsResponse(SuccessfulResponseDataSchema):
    data: NetworkAlertsData


class GetSupportStateResponse(SuccessfulResponseDataSchema):
    data: SupportState


class CreateSupportTicketResponse(SuccessfulResponseDataSchema):
    data: SupportTicketItem


class GetSupportThreadResponse(SuccessfulResponseDataSchema):
    data: SupportThread


class CreateSupportMessageResponse(SuccessfulResponseDataSchema):
    data: SupportMessageItem


class ResolveSupportTicketResponse(SuccessfulResponseDataSchema):
    data: SupportTicketItem


class GetRelayAuditResponse(SuccessfulResponseDataSchema):
    data: RelayAudit


class GetAdminLoginClientsResponse(SuccessfulResponseDataSchema):
    data: list[AdminLoginClient]


class PasskeyVaultChallengeResponse(SuccessfulResponseDataSchema):
    data: PasskeyVaultChallenge


class PasskeyVaultEntryResponse(SuccessfulResponseDataSchema):
    data: PasskeyVaultEntry


class PasskeyVaultListResponse(SuccessfulResponseDataSchema):
    data: list[PasskeyVaultEntry]


class PasskeyVaultBlobResponse(SuccessfulResponseDataSchema):
    data: PasskeyVaultBlob


class PasskeyVaultDeletedResponse(SuccessfulResponseDataSchema):
    data: None = None


class GetBlockedStatusesResponse(SuccessfulResponseDataSchema):
    data: BlockedStatusesData


class GetBlockedPrefixesResponse(SuccessfulResponseDataSchema):
    data: BlockedPrefixesData


class GetCompromisedStatusResponse(SuccessfulResponseDataSchema):
    data: CompromisedStatus


class GetCompromisedStatusesResponse(SuccessfulResponseDataSchema):
    data: CompromisedStatusesData


class GetAiUsageResponse(SuccessfulResponseDataSchema):
    data: AiUsageSummary
