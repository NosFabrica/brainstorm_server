"""Account labels, the campaigns behind them and their history (`account_label`,
`label_campaign`, `account_label_history`)."""

from datetime import datetime

from sqlalchemy import func, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession as AsyncDBSession

from app.db_models import AccountLabel, AccountLabelHistory, LabelCampaign

CONFIRMED = "confirmed"
# Labels that hold an account at 0. Never spam: that is a lower score, not none.
ZEROED = ("scam", "impersonation")
CAMPAIGN = "campaign"


def _in_force():
    return (
        AccountLabel.state == CONFIRMED,
        or_(AccountLabel.expires_at.is_(None), AccountLabel.expires_at > func.now()),
    )


async def select_zeroed_by_label_on_db(db: AsyncDBSession) -> set[str]:
    result = await db.execute(
        select(AccountLabel.pubkey).where(*_in_force(), AccountLabel.label.in_(ZEROED))
    )
    return set(result.scalars().all())


async def select_labels_in_force_on_db(
    db: AsyncDBSession, pubkeys: list[str], labels: tuple[str, ...]
) -> list[AccountLabel]:
    result = await db.execute(
        select(AccountLabel).where(
            *_in_force(),
            AccountLabel.pubkey.in_(pubkeys),
            AccountLabel.label.in_(labels),
        )
    )
    return list(result.scalars().all())


async def select_labels_on_db(
    db: AsyncDBSession, pubkeys: list[str]
) -> dict[tuple[str, str], AccountLabel]:
    """Locked, so two batches about one account don't overwrite each other."""
    result = await db.execute(
        select(AccountLabel)
        .where(AccountLabel.pubkey.in_(pubkeys))
        .order_by(AccountLabel.pubkey, AccountLabel.label)
        .with_for_update()
    )
    return {(r.pubkey, r.label): r for r in result.scalars().all()}


async def select_label_on_db(
    db: AsyncDBSession, pubkey: str, label: str
) -> AccountLabel | None:
    return await db.get(AccountLabel, (pubkey, label), with_for_update=True)


def labels_statement(state: str | None, label: str | None, appealed: bool):
    """For the review page: appeals oldest first, else scored accounts first."""
    stmt = select(AccountLabel)
    if state:
        stmt = stmt.where(AccountLabel.state == state)
    if label:
        stmt = stmt.where(AccountLabel.label == label)
    if appealed:
        return stmt.where(AccountLabel.appealed_at.is_not(None)).order_by(
            AccountLabel.appealed_at, AccountLabel.pubkey
        )
    return stmt.order_by(
        AccountLabel.scored.desc(), AccountLabel.updated_at.desc(), AccountLabel.pubkey
    )


def campaigns_statement(state: str | None):
    stmt = select(LabelCampaign)
    if state:
        stmt = stmt.where(LabelCampaign.state == state)
    return stmt.order_by(LabelCampaign.accounts.desc(), LabelCampaign.id)


async def count_labels_on_db(db: AsyncDBSession) -> list[tuple[str, str, int]]:
    result = await db.execute(
        select(AccountLabel.state, AccountLabel.label, func.count()).group_by(
            AccountLabel.state, AccountLabel.label
        )
    )
    return [(state, label, n) for state, label, n in result.all()]


async def count_appeals_on_db(db: AsyncDBSession) -> int:
    result = await db.execute(
        select(func.count()).where(AccountLabel.appealed_at.is_not(None))
    )
    return result.scalar_one()


async def count_campaigns_on_db(db: AsyncDBSession) -> dict[str, int]:
    result = await db.execute(
        select(LabelCampaign.state, func.count()).group_by(LabelCampaign.state)
    )
    return {state: n for state, n in result.all()}


async def upsert_campaign_on_db(db: AsyncDBSession, values: dict) -> bool:
    """Insert a proposed campaign, or refresh one nobody has decided. True when new."""
    stmt = insert(LabelCampaign).values(state="proposed", **values)
    inserted = await db.execute(
        stmt.on_conflict_do_nothing().returning(LabelCampaign.id)
    )
    if inserted.scalar_one_or_none() is not None:
        return True
    await db.execute(
        update(LabelCampaign)
        .where(LabelCampaign.id == values["id"], LabelCampaign.state == "proposed")
        .values(accounts=values["accounts"], updated_at=func.now())
    )
    return False


async def select_decided_campaigns_on_db(db: AsyncDBSession) -> list[tuple[str, str]]:
    result = await db.execute(
        select(LabelCampaign.id, LabelCampaign.state).where(
            LabelCampaign.state != "proposed"
        )
    )
    return [(id_, state) for id_, state in result.all()]


async def select_campaign_states_on_db(
    db: AsyncDBSession, ids: list[str]
) -> dict[str, str]:
    """Share-locked, so a decision made meanwhile waits and then covers these rows."""
    result = await db.execute(
        select(LabelCampaign.id, LabelCampaign.state)
        .where(LabelCampaign.id.in_(ids))
        .with_for_update(read=True)
    )
    return {id_: state for id_, state in result.all()}


async def decide_campaign_on_db(
    db: AsyncDBSession, campaign: str, state: str, by: str, at: datetime
) -> LabelCampaign | None:
    """Set the campaign's state, and that of every label it alone decided."""
    result = await db.execute(
        update(LabelCampaign)
        .where(LabelCampaign.id == campaign)
        .values(state=state, decided_by=by, decided_at=at, updated_at=func.now())
        .returning(LabelCampaign)
    )
    row = result.scalar_one_or_none()
    if row is not None:
        await db.execute(
            update(AccountLabel)
            .where(
                AccountLabel.campaign == campaign, AccountLabel.decided_by == CAMPAIGN
            )
            .values(state=state, decided_at=at, updated_at=func.now())
        )
    return row


async def select_history_on_db(
    db: AsyncDBSession, pubkey: str
) -> list[AccountLabelHistory]:
    """The account's own changes and those of the campaigns it is in."""
    campaigns = select(AccountLabel.campaign).where(
        AccountLabel.pubkey == pubkey, AccountLabel.campaign.is_not(None)
    )
    result = await db.execute(
        select(AccountLabelHistory)
        .where(
            or_(
                AccountLabelHistory.pubkey == pubkey,
                AccountLabelHistory.pubkey.is_(None)
                & AccountLabelHistory.campaign.in_(campaigns),
            )
        )
        .order_by(AccountLabelHistory.id.desc())
        .limit(100)
    )
    return list(result.scalars().all())
