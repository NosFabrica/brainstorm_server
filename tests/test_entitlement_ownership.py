"""Only `entitlement` changes a user's policy, block flag or recorded grant.

A new call site that writes them itself brings back the copies this module
replaced, and the lock they forgot to take."""

from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app"
OWNED_WRITES = (
    "set_scheduling_for_pubkey_on_db",
    "set_billing_blocked_on_db",
    "clear_granted_scheduling_on_db",
)
MAY_NAME_THEM = {
    APP / "services" / "entitlement.py",
    APP / "repos" / "brainstorm_nsec.py",
    APP / "repos" / "user_subscription_repo.py",
}


def test_nothing_else_calls_the_entitlement_writes():
    offenders = sorted(
        f"{path.relative_to(APP)}: {name}"
        for path in APP.rglob("*.py")
        if path not in MAY_NAME_THEM
        for name in OWNED_WRITES
        if name in path.read_text()
    )

    assert offenders == []
