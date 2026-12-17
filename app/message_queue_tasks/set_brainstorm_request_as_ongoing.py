from app.core.database import db_session
from app.core.loggr import loggr
from app.db_models import BrainstormRequestStatus
from app.repos.brainstorm_request_repo import (
    update_brainstorm_request_result_by_id_on_db,
)

logger = loggr.get_logger(__name__)


async def process_job_started_message(message: dict):
    request_id = message["id"]

    async with db_session() as db:
        await update_brainstorm_request_result_by_id_on_db(
            db,
            brainstorm_request_id=request_id,
            status=BrainstormRequestStatus.ONGOING,
            count_values="",
        )
        await db.commit()
