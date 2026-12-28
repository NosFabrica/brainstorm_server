"""Account labels: what the labelling service found, and what a person decided.

A service outside this repository watches new posts and sends what it finds to
`/internal/labels`: accounts (scam, spam, impersonation, bot) and campaigns, posts
many accounts share. A finding is only a proposal. Two things confirm one:

- an admin, for an account or for a whole campaign (`/admin/labels`);
- a campaign an admin confirmed, for every account in it, later ones too.

`bot` is the exception: it is not an accusation and costs nothing, so a confident
one stands without an admin. What an admin decided is never overwritten by the service.

What a confirmed label does, each behind its own switch, both off by default:

- `LABELS_ENFORCE`: scam and impersonation are held at 0 in every GrapeRank run, as a
  compromised account is (`blocked_pubkey_repo.select_held_pubkeys_on_db`), from each
  Observer's next run. The account's own follows stay in the graph, so taking the
  label back brings its score back.
- `LABELS_PUBLIC`: `/labels` tells readers of scam, impersonation and bot, and the
  account may ask for a review. `spam` and `private` are never told.

`private` is an account a person must look at. Only its key is kept; it is neither
shown, nor scored, nor explained. Blocking it is `/admin/blocked`.
"""

from datetime import datetime, timedelta

from app.core.config import settings
from app.core.database import db_session
from app.core.loggr import loggr
from app.db_models import AccountLabel, AccountLabelHistory, LabelCampaign
from app.repos.label_repo import (
    CAMPAIGN,
    CONFIRMED,
    count_appeals_on_db,
    count_campaigns_on_db,
    count_labels_on_db,
    decide_campaign_on_db,
    select_campaign_states_on_db,
    select_decided_campaigns_on_db,
    select_history_on_db,
    select_label_on_db,
    select_labels_in_force_on_db,
    select_labels_on_db,
    upsert_campaign_on_db,
)
from app.schemas.label_schemas import (
    AccountFinding,
    CampaignFinding,
    CampaignState,
    LabelStatus,
    LabelSummary,
)
from app.utils.datetimes import utc_now

logger = loggr.get_logger(__name__)

SERVICE = "service"
PROPOSED, REJECTED = "proposed", "rejected"
WARNED = ("scam", "impersonation")
BOT_CONFIDENCE = 0.8
# Spam stops; a scam doesn't become honest.
SPAM_LASTS = timedelta(days=30)


def _judged(f: AccountFinding, campaigns: dict[str, str]) -> tuple[str, str | None]:
    """(state, decided_by) of a finding nobody has decided."""
    if f.campaign is not None:
        state = campaigns.get(f.campaign, PROPOSED)
        return state, None if state == PROPOSED else CAMPAIGN
    if f.label == "bot" and f.source == "model" and f.confidence >= BOT_CONFIDENCE:
        return CONFIRMED, SERVICE
    return PROPOSED, None


async def record_campaigns(found: list[CampaignFinding]) -> int:
    """How many were new."""
    new = 0
    async with db_session() as db:
        for c in found:
            if await upsert_campaign_on_db(db, c.model_dump(mode="json")):
                new += 1
                db.add(
                    AccountLabelHistory(
                        campaign=c.id, label=c.label, state=PROPOSED, by=SERVICE
                    )
                )
        await db.commit()
    return new


async def decided_campaigns() -> list[CampaignState]:
    async with db_session() as db:
        rows = await select_decided_campaigns_on_db(db)
    return [CampaignState.model_validate({"id": i, "state": s}) for i, s in rows]


async def record_accounts(found: list[AccountFinding]) -> int:
    """Record findings; how many labels changed state. One an admin decided keeps
    the admin's word, and is only marked as seen again."""
    now, changed = utc_now(), 0
    # In one order everywhere, so two batches can't hold what the other waits for.
    found = sorted(found, key=lambda f: (f.pubkey, f.label))
    async with db_session() as db:
        campaigns = await select_campaign_states_on_db(
            db, sorted({f.campaign for f in found if f.campaign})
        )
        rows = await select_labels_on_db(db, sorted({f.pubkey for f in found}))
        for f in found:
            state, by = _judged(f, campaigns)
            expires = now + SPAM_LASTS if f.label == "spam" else None
            row = rows.get((f.pubkey, f.label))
            if row is None:
                row = AccountLabel(pubkey=f.pubkey, label=f.label, state="")
                rows[(f.pubkey, f.label)] = row
                db.add(row)
            elif row.decided_by not in (None, SERVICE, CAMPAIGN):
                row.expires_at = expires
                continue
            elif by is None and row.decided_by is not None:
                state, by = row.state, row.decided_by
            if state != row.state:
                changed += 1
                db.add(
                    AccountLabelHistory(
                        pubkey=f.pubkey,
                        campaign=f.campaign,
                        label=f.label,
                        state=state,
                        by=by or SERVICE,
                    )
                )
                row.state, row.decided_by = state, by
                row.decided_at = now if by else None
            row.confidence, row.evidence = f.confidence, f.evidence
            row.event_ids, row.copies = list(f.event_ids), f.copies
            row.campaign, row.source = f.campaign or row.campaign, f.source
            row.scored, row.expires_at = f.scored, expires
        await db.commit()
    return changed


async def decide_campaign(
    campaign: str, state: str, note: str | None, by: str
) -> LabelCampaign | None:
    """None when there is no such campaign. Labels an admin decided one by one stay."""
    async with db_session() as db:
        row = await decide_campaign_on_db(db, campaign, state, by, utc_now())
        if row is None:
            return None
        db.add(
            AccountLabelHistory(
                campaign=campaign, label=row.label, state=state, by=by, note=note
            )
        )
        await db.commit()
        await db.refresh(row)
    logger.info(f"labels: campaign {state} by {by}")
    return row


async def decide_label(
    pubkey: str, label: str, state: str, note: str | None, by: str
) -> AccountLabel | None:
    """None when the account has no such label. Answers a pending appeal too."""
    async with db_session() as db:
        row = await select_label_on_db(db, pubkey, label)
        if row is None:
            return None
        row.state, row.decided_by, row.decided_at = state, by, utc_now()
        row.appealed_at = None
        db.add(
            AccountLabelHistory(
                pubkey=pubkey, label=label, state=state, by=by, note=note
            )
        )
        await db.commit()
        await db.refresh(row)
    logger.info(f"labels: an account's label {state} by {by}")
    return row


async def label_summary() -> LabelSummary:
    async with db_session() as db:
        accounts: dict[str, dict[str, int]] = {}
        for state, label, n in await count_labels_on_db(db):
            accounts.setdefault(state, {})[label] = n
        return LabelSummary(
            enforced=settings.labels_enforce,
            public=settings.labels_public,
            campaigns=await count_campaigns_on_db(db),
            accounts=accounts,
            appeals=await count_appeals_on_db(db),
        )


async def label_history(pubkey: str) -> list[AccountLabelHistory]:
    async with db_session() as db:
        return await select_history_on_db(db, pubkey)


async def check_labels(pubkeys: list[str]) -> list[LabelStatus]:
    """What readers may be told of each, in the order asked."""
    found: dict[str, dict[str, AccountLabel]] = {}
    if settings.labels_public:
        async with db_session() as db:
            rows = await select_labels_in_force_on_db(db, pubkeys, (*WARNED, "bot"))
        for row in rows:
            found.setdefault(row.pubkey, {})[row.label] = row
    out = []
    for pk in pubkeys:
        labels = found.get(pk, {})
        harm = next((labels[name] for name in WARNED if name in labels), None)
        out.append(
            LabelStatus.model_validate(
                {
                    "pubkey": pk,
                    "label": harm.label if harm else None,
                    "copies": harm.copies if harm else None,
                    "bot": "bot" in labels,
                }
            )
        )
    return out


async def appeal(pubkey: str, text: str) -> bool:
    """Ask an admin to look again at every label readers are warned of. False when
    there is none. The label stands until they answer."""
    if not settings.labels_public:
        return False
    now: datetime = utc_now()
    async with db_session() as db:
        rows = await select_labels_in_force_on_db(db, [pubkey], WARNED)
        for row in rows:
            row.appeal, row.appealed_at = text, now
            db.add(
                AccountLabelHistory(
                    pubkey=pubkey, label=row.label, state="appealed", by=pubkey
                )
            )
        await db.commit()
    return bool(rows)
