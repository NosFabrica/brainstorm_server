"""Patch a repo call wherever it is made: the module under test, and
`entitlement_service` for the writes that module owns."""

from app.services import entitlement_service


def patch_seams(monkeypatch, module, seams) -> None:
    for name, mock in seams:
        owners = [m for m in (module, entitlement_service) if hasattr(m, name)]
        assert owners, f"nothing calls {name}"
        for owner in owners:
            monkeypatch.setattr(owner, name, mock)
