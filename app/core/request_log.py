"""Two log lines per HTTP request: its start, and its status and time."""

import random
import string
import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.loggr import loggr
from app.utils.log_redaction import redact_path

logger = loggr.get_logger(__name__)


class LogRequests:
    """Plain ASGI, not `@app.middleware("http")`, which passes every response
    through a task and a stream of its own. The time is up to the response's
    first byte, as it was there; a request that raises logs no second line."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        idem = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
        logger.info(f"rid={idem} start request path={redact_path(scope['path'])}")
        start_time = time.time()

        async def send_logged(message: Message) -> None:
            if message["type"] == "http.response.start":
                process_time = (time.time() - start_time) * 1000
                logger.info(
                    f"rid={idem} completed_in="
                    f"{process_time:.2f}ms status_code={message['status']}"
                )
            await send(message)

        await self.app(scope, receive, send_logged)
