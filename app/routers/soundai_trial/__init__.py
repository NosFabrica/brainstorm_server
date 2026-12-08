"""The SoundAI trial: an admin-only pass-through to GetSoundAI's model server,
for benchmarking it from staging (stories/soundai-trial/1). Off unless
SOUNDAI_TRIAL_ENABLED; to remove the trial, delete this package and its
settings (see this package's CLAUDE.md)."""

from fastapi import APIRouter, Depends

from app.core.config import settings

PREFIX = "/admin/soundaiTrial"


def include_soundai_trial_router(target: APIRouter) -> None:
    """Mount the trial's routes only where it is turned on, behind the admin
    sign-in. Call it before `/admin` is included, so this prefix is matched first."""
    if not settings.soundai_trial_enabled:
        return
    from app.routers.admin.router import verify_admin_access
    from app.routers.soundai_trial.router import router
    from app.utils.api_validators import verify_token

    target.include_router(
        router=router,
        prefix=PREFIX,
        tags=["soundai-trial"],
        dependencies=[Depends(verify_token), Depends(verify_admin_access)],
    )
