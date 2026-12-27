import json
from datetime import datetime, timezone
from typing import Any, ClassVar
from urllib.parse import urlparse

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)
from pydantic.networks import validate_email

from app.core.config import settings
from app.schemas.graperank_schemas import GrapeRankPresetTemplate
from app.schemas.nostr_event import NostrEvent
from app.services.dictionary_copy_build import parse_concept_coordinate
from app.utils.shorturl_entities import (
    EntityKind,
    check_relay_encodable,
    check_relay_search,
    normalize_entity_key,
)

# The largest value a PostgreSQL INTEGER column holds.
INT32_MAX = 2_147_483_647


class CreateBrainstormRequestBody(BaseModel):
    # Not read: a run uses the algorithm its Observer is on. Kept so a caller
    # that still sends it is not refused.
    algorithm: str | None = None
    parameters: str
    pubkey: str


class SubmitNostrAuthChallengeBody(BaseModel):
    signed_event: dict


class SubmitFollowListBody(BaseModel):
    signed_event: NostrEvent


class GetTrustSignalsBody(BaseModel):
    pubkeys: list[str]


class SetAssistantTreasureMapBody(BaseModel):
    """Turn on and Update now are `true`; Turn off is `false`. Whose Assistant
    comes from the session, never from the request."""

    on: StrictBool


# A NIP-44 payload is at most 65,535 bytes of plaintext, about 87.5 KB of base64.
MAX_NIP44_PAYLOAD = 90_000


_HEX_PUBKEY = r"^[0-9a-f]{64}$"


class PublishAssistantAgentKeysBody(BaseModel):
    """The Assistant's new AI key list, NIP-44 encrypted owner -> Assistant, and
    the version it was edited from: the GET's `id` as `previousId` and its
    `createdAt` as `previousCreatedAt`. Both null or absent when there was none;
    each one given must match the newest version. Whose Assistant comes from the
    session, never from the request."""

    model_config = ConfigDict(extra="ignore")

    ciphertext: str = Field(min_length=1, max_length=MAX_NIP44_PAYLOAD)
    previous_created_at: StrictInt | None = Field(
        default=None, alias="previousCreatedAt"
    )
    previous_id: str | None = Field(
        default=None, alias="previousId", pattern=_HEX_PUBKEY
    )


class AssistantDictionaryBody(BaseModel):
    """The community concepts to add to, or withdraw from, the caller's
    Assistant's Dictionary: 1 to 10 kind-39998 coordinates (ADR
    assistant-dictionary/0001 D1). Whose Assistant comes from the session."""

    concepts: list[str] = Field(min_length=1, max_length=10)

    @field_validator("concepts")
    @classmethod
    def _concept_coordinates(cls, value: list[str]) -> list[str]:
        for coordinate in value:
            if parse_concept_coordinate(coordinate) is None:
                raise ValueError(f"not a kind-39998 coordinate: {coordinate!r}")
        return value


class SetGrapeRankPresetBody(BaseModel):
    preset: GrapeRankPresetTemplate


class RefreshSubscriptionBody(BaseModel):
    """The checkout redirect's `subscriptionId`, and nothing else it echoes.

    The redirect also carries a `ref`, deliberately not taken: the reference is
    the signed-in caller's pubkey, which the token already says. Absent entirely
    on a `pending` return, which Flash issues no id for.
    """

    # Flash ids are UUIDs; the bound only keeps something absurd out of a URL.
    subscription_id: str | None = Field(default=None, max_length=200)


class CreateShortUrlBody(BaseModel):
    # Hints only for an entity loaded from outside Brainstorm. Seven is plenty
    # and bounds the stored row.
    MAX_RELAYS: ClassVar[int] = 7

    kind: EntityKind
    key: str = Field(
        description="Entity key for the kind; normalised to its stored form."
    )
    relays: list[str] = Field(
        default_factory=list,
        max_length=MAX_RELAYS,
        description="Relay hints; each a ws:// or wss:// URL with a host.",
    )

    @field_validator("relays")
    @classmethod
    def _relays_well_formed(cls, relays: list[str]) -> list[str]:
        """Returns the stripped relays, so stored values match what was checked."""
        cleaned = []
        for relay in relays:
            stripped = relay.strip()
            parsed = urlparse(stripped)
            if (
                parsed.scheme not in ("ws", "wss")
                or not parsed.netloc
                or not check_relay_encodable(stripped)
            ):
                raise ValueError(f"{relay!r} is not a ws:// or wss:// URL with a host")
            if not check_relay_search(stripped):
                cleaned.append(stripped)
        return cleaned

    @model_validator(mode="after")
    def _key_fits_kind(self) -> "CreateShortUrlBody":
        self.key = normalize_entity_key(self.kind, self.key)
        return self


class SetUserSchedulingBody(BaseModel):
    scheduling_id: int


class CreateSchedulingBody(BaseModel):
    # Bounded because Swagger's "Try it out" sends the schema example verbatim,
    # and the router cannot tell that from a deliberate body. A 0 cadence makes
    # is_overdue always true, so everyone on the policy is recalculated forever.
    name: str = Field(min_length=1)
    schedule_interval_seconds: int = Field(gt=0)
    priority: int = 0
    enabled: bool = True
    is_default: bool = False
    # Whether this policy may appear on the public pricing page. `name` is what
    # the picker shows, so this form is where a tier is defined outright.
    is_public: bool = False
    support_included: bool = False
    # Whether accounts on this policy may choose their algorithm and edit weights.
    score_tuning_included: bool = False
    manual_quota_limit: int = Field(default=20, ge=1)
    manual_quota_window_seconds: int = Field(default=604800, gt=0)
    # The AI gateway's allowance (ADR ai-gateway/0001 D4): tokens per rolling
    # window; null is uncapped, 0 is no AI. Both columns are INTEGER: past
    # INT32_MAX is a 422 here, not a 500 at the write.
    ai_token_limit: int | None = Field(default=None, ge=0, le=INT32_MAX)
    ai_token_window_seconds: int = Field(default=2592000, gt=0, le=INT32_MAX)


class BulkAssignSchedulingBody(BaseModel):
    pubkeys: list[str]


class UpdateSchedulingBody(BaseModel):
    """Partial: only supplied fields change. Same bounds as create."""

    name: str | None = Field(default=None, min_length=1)
    schedule_interval_seconds: int | None = Field(default=None, gt=0)
    priority: int | None = None
    enabled: bool | None = None
    is_default: bool | None = None
    is_public: bool | None = None
    support_included: bool | None = None
    score_tuning_included: bool | None = None
    manual_quota_limit: int | None = Field(default=None, ge=1)
    manual_quota_window_seconds: int | None = Field(default=None, gt=0)
    # An explicit null uncaps the Policy; left out, the limit is kept.
    ai_token_limit: int | None = Field(default=None, ge=0, le=INT32_MAX)
    ai_token_window_seconds: int | None = Field(default=None, gt=0, le=INT32_MAX)

    @model_validator(mode="after")
    def _window_is_never_null(self) -> "UpdateSchedulingBody":
        # Its column is NOT NULL: an explicit null would be a 500 at the write.
        if "ai_token_window_seconds" in self.model_fields_set and (
            self.ai_token_window_seconds is None
        ):
            raise ValueError("ai_token_window_seconds can't be null")
        return self


_DIAGNOSTICS_MAX_KEYS = 50
_DIAGNOSTICS_MAX_KEY_LENGTH = 100


class CloseSupportTicketBody(BaseModel):
    """A closing note is optional; absent means close without saying more."""

    message: str | None = Field(default=None, min_length=1, max_length=10_000)


class UpdateSupportTicketBody(BaseModel):
    # Free string, like the category at filing: the set is open.
    category: str = Field(min_length=1, max_length=64)


class CreateSupportMessageBody(BaseModel):
    body: str = Field(min_length=1, max_length=10_000)


class CreateSupportTicketBody(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=10_000)
    # Free string, not an Enum: the set is open and grows client-side.
    category: str = Field(min_length=1, max_length=64)
    notify_email: str | None = Field(default=None, max_length=320)
    # Flat {label: value}, as the UI's snapshot renders it.
    diagnostics: dict[str, str] | None = None

    @field_validator("subject", mode="before")
    @classmethod
    def _strip_subject(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("notify_email")
    @classmethod
    def _check_email(cls, v: str | None) -> str | None:
        # Validated, but stored as typed: EmailStr would normalize it.
        if v is not None:
            validate_email(v)
        return v

    @field_validator("diagnostics")
    @classmethod
    def _bound_diagnostics(cls, v: dict[str, str] | None) -> dict[str, str] | None:
        if v is None:
            return v
        if len(v) > _DIAGNOSTICS_MAX_KEYS:
            raise ValueError(f"at most {_DIAGNOSTICS_MAX_KEYS} diagnostics entries")
        if any(len(k) > _DIAGNOSTICS_MAX_KEY_LENGTH for k in v):
            raise ValueError(
                f"diagnostics labels are at most {_DIAGNOSTICS_MAX_KEY_LENGTH} chars"
            )
        if len(json.dumps(v).encode()) > settings.support_diagnostics_max_bytes:
            raise ValueError(
                f"diagnostics exceed {settings.support_diagnostics_max_bytes} bytes"
            )
        return v


_B64URL = r"^[A-Za-z0-9_-]+$"


class PutPasskeyVaultBody(BaseModel):
    """A passkey-locked key copy. Only its owner, holding a Session, writes one."""

    model_config = ConfigDict(populate_by_name=True)

    credential_id: str = Field(alias="credentialId", max_length=1024, pattern=_B64URL)
    # SPKI DER of the credential's public key, base64url — getPublicKey().
    public_key: str = Field(alias="publicKey", max_length=2048, pattern=_B64URL)
    alg: int
    blob: str
    label: str | None = Field(default=None, max_length=64)

    # A sealed 32-byte key is ~250 bytes; this bounds the row, not the format.
    MAX_BLOB_BYTES: ClassVar[int] = 4096

    @field_validator("blob")
    @classmethod
    def _blob_fits(cls, blob: str) -> str:
        if len(blob.encode()) > cls.MAX_BLOB_BYTES:
            raise ValueError(f"blob exceeds {cls.MAX_BLOB_BYTES} bytes")
        return blob


class PasskeyAssertion(BaseModel):
    """A WebAuthn get() response, every buffer base64url."""

    model_config = ConfigDict(populate_by_name=True)

    credential_id: str = Field(alias="credentialId", max_length=1024, pattern=_B64URL)
    client_data_json: str = Field(
        alias="clientDataJSON", max_length=4096, pattern=_B64URL
    )
    authenticator_data: str = Field(
        alias="authenticatorData", max_length=4096, pattern=_B64URL
    )
    signature: str = Field(max_length=2048, pattern=_B64URL)


class OpenPasskeyVaultBody(BaseModel):
    assertion: PasskeyAssertion


def _naive_utc(cls, value: datetime | None) -> datetime | None:
    """An aware time → naive UTC, as the DB stores it; a naive one is read as UTC."""
    if value is not None and value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


class CompromisedPubkeyBody(BaseModel):
    """`PUT /admin/compromised/{pubkey}`. The proof is `proof_event`, the whole
    signed event, or `proof_event_id` (hex, note1… or nevent1…), which the server
    fetches from the nevent's relay hints and its own relays; either way it is
    signature-checked and stored whole. A field left out keeps its stored value,
    so a new account needs a proof and a later call may send only what changes
    (`successor_pubkey: null` clears it)."""

    proof_event: dict[str, Any] | None = None
    proof_event_id: str | None = None
    successor_pubkey: str | None = None  # npub or hex; stored as hex
    # The new account's post about the move: hex, note1… or nevent1…; stored as hex.
    successor_event_id: str | None = None
    # From when the key may have been in someone else's hands; stored as naive UTC.
    compromised_since: datetime | None = None
    reason: str | None = Field(default=None, max_length=2000)

    _since = field_validator("compromised_since")(_naive_utc)

    @field_validator("successor_event_id")
    @classmethod
    def _successor_event(cls, value: str | None) -> str | None:
        from app.services.compromised_service import parse_event_id

        return None if value is None else parse_event_id(value)

    @field_validator("proof_event_id")
    @classmethod
    def _event_id(cls, value: str | None) -> str | None:
        from app.services.compromised_service import parse_event_id

        if value is not None:
            parse_event_id(
                value
            )  # kept as sent: an nevent's relay hints are read later
        return value

    @field_validator("successor_pubkey")
    @classmethod
    def _successor(cls, value: str | None) -> str | None:
        from app.services.compromised_service import parse_pubkey

        return None if value is None else parse_pubkey(value)

    @model_validator(mode="after")
    def _one_proof(self) -> "CompromisedPubkeyBody":
        if self.proof_event is not None and self.proof_event_id is not None:
            raise ValueError("Send proof_event or proof_event_id, not both.")
        return self


class CheckCompromisedBody(BaseModel):
    """`POST /compromised`: up to 500 pubkeys (npub or hex)."""

    pubkeys: list[str] = Field(min_length=1)


class BlockedPubkeyBody(BaseModel):
    """`PUT /admin/blocked/{pubkey}`. `case_ref` is our own case number and
    nothing else: too short for an event id, and no characters a link needs."""

    model_config = ConfigDict(extra="forbid")

    case_ref: str | None = Field(
        default=None, min_length=1, max_length=40, pattern=r"^[A-Za-z0-9 #_-]+$"
    )


class CheckBlockedBody(BaseModel):
    """`POST /blocked`: up to 50 pubkeys (npub or hex)."""

    pubkeys: list[str] = Field(min_length=1)


class CompromisedMetadataBody(BaseModel):
    """`PATCH /admin/compromised/{pubkey}`: the successor, its post about the
    move and/or the note of a marked account, nothing else, and no zeroing. A field left out stays;
    `null` clears it."""

    successor_pubkey: str | None = None  # npub or hex; stored as hex
    # The new account's post about the move: hex, note1… or nevent1…; stored as hex.
    successor_event_id: str | None = None
    # From when the key may have been in someone else's hands; stored as naive UTC.
    compromised_since: datetime | None = None
    reason: str | None = Field(default=None, max_length=2000)

    _since = field_validator("compromised_since")(_naive_utc)

    @field_validator("successor_pubkey")
    @classmethod
    def _successor(cls, value: str | None) -> str | None:
        from app.services.compromised_service import parse_pubkey

        return None if value is None else parse_pubkey(value)

    @field_validator("successor_event_id")
    @classmethod
    def _successor_event(cls, value: str | None) -> str | None:
        from app.services.compromised_service import parse_event_id

        return None if value is None else parse_event_id(value)
