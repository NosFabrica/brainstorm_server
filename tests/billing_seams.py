"""Patch a repo call where it is made: the module under test, or `entitlement`
for the writes that module owns."""

from app.services import entitlement


def patch_seams(monkeypatch, module, seams) -> None:
    for name, mock in seams:
        owner = module if hasattr(module, name) else entitlement
        monkeypatch.setattr(owner, name, mock)
