"""Account labels on the wire (app/services/label_service.py)."""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from app.schemas.request_response_schemas import SuccessfulResponseDataSchema

Harm = Literal["scam", "spam", "impersonation"]
# `private` is an account a person has to look at. Only its key is kept: neither
# this server nor the labelling service says why.
Label = Literal["scam", "spam", "impersonation", "bot", "private"]
State = Literal["proposed", "confirmed", "rejected"]
Decision = Literal["confirmed", "rejected"]
Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
CampaignId = Annotated[str, StringConstraints(min_length=1, max_length=300)]
Evidence = Annotated[str, StringConstraints(max_length=500)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Example(_Strict):
    pubkey: Hex
    event_ids: list[Hex] = Field(max_length=20)


class CampaignFinding(_Strict):
    id: CampaignId
    label: Harm
    bot: bool
    evidence: Evidence
    accounts: int = Field(ge=0)
    examples: list[Example] = Field(max_length=5)


class CampaignFindingsBody(_Strict):
    campaigns: list[CampaignFinding] = Field(max_length=100)


class AccountFinding(_Strict):
    pubkey: Hex
    label: Label
    bot: bool = False
    confidence: float = Field(default=0, ge=0, le=1)
    evidence: Evidence = ""
    event_ids: list[Hex] = Field(default_factory=list, max_length=20)
    copies: Hex | None = None
    campaign: CampaignId | None = None
    source: Literal["rules", "model", "campaign", "guard"] = "guard"
    scored: bool = False

    @model_validator(mode="after")
    def _private_says_nothing(self) -> "AccountFinding":
        if self.label == "private" and self.model_fields_set - {"pubkey", "label"}:
            raise ValueError("a private finding is its pubkey and nothing else")
        return self


class AccountFindingsBody(_Strict):
    accounts: list[AccountFinding] = Field(max_length=500)


class CampaignState(BaseModel):
    id: str
    state: Decision


class CampaignStates(BaseModel):
    campaigns: list[CampaignState]


class CampaignDecisionBody(_Strict):
    id: CampaignId
    state: Decision
    note: str | None = Field(default=None, max_length=1000)


class LabelDecisionBody(_Strict):
    pubkey: Hex
    label: Label
    state: Decision
    note: str | None = Field(default=None, max_length=1000)


class LabelCampaignItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    label: Harm
    bot: bool
    evidence: str
    examples: list[Example]
    accounts: int
    state: State
    decided_by: str | None
    decided_at: datetime | None
    created_at: datetime


class AccountLabelItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    pubkey: str
    label: Label
    state: State
    confidence: float
    evidence: str
    event_ids: list[str]
    copies: str | None
    campaign: str | None
    source: str
    scored: bool
    decided_by: str | None
    decided_at: datetime | None
    expires_at: datetime | None
    appeal: str | None
    appealed_at: datetime | None
    created_at: datetime


class LabelHistoryItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    campaign: str | None
    label: Label
    state: str
    by: str
    note: str | None
    at: datetime


class LabelSummary(BaseModel):
    """`/admin/labels/summary`: what waits, and whether labels do anything yet."""

    enforced: bool
    public: bool
    campaigns: dict[str, int]
    accounts: dict[str, dict[str, int]]  # state -> label -> how many
    appeals: int


class CheckLabelsBody(BaseModel):
    pubkeys: list[str] = Field(min_length=1)  # npub or hex


class LabelStatus(BaseModel):
    """What readers are told of an account. Never why, and never `spam`."""

    pubkey: str
    label: Literal["scam", "impersonation"] | None
    copies: str | None
    bot: bool


class LabelStatusesData(BaseModel):
    results: list[LabelStatus]


class GetLabelStatusesResponse(SuccessfulResponseDataSchema):
    data: LabelStatusesData


class AppealBody(_Strict):
    text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)
    ]


class AppealData(BaseModel):
    appealed: bool


class AppealResponse(SuccessfulResponseDataSchema):
    data: AppealData
