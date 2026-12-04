import asyncio
import random
import string
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi_pagination import add_pagination

from app.core.admin_whitelist import init_admin_whitelist
from app.core.background_tasks import BackgroundTasks, on_sigterm
from app.core.billing_admin_whitelist import init_billing_admin_whitelist
from app.core.config import settings
from app.core.flash import aclose as flash_aclose
from app.core.loggr import loggr
from app.core.search_relay import aclose as search_relay_aclose
from app.core.sql_admin_panel import add_sql_admin_panel
from app.cronjobs.billing_sync import billing_sync_cronjob
from app.cronjobs.expire_support_diagnostics import expire_support_diagnostics_cronjob
from app.cronjobs.fail_stale_ongoing_brainstorm_requests import (
    fail_stale_ongoing_brainstorm_requests_cronjob,
)
from app.cronjobs.graph_snapshot_refresh import graph_snapshot_refresh_cronjob
from app.cronjobs.mcp_oauth_sweep import mcp_oauth_sweep_cronjob
from app.cronjobs.periodic_graperank_trigger import periodic_graperank_trigger_cronjob
from app.cronjobs.retry_compromised_zeroing import retry_compromised_zeroing_cronjob
from app.cronjobs.scheduler import scheduler_cronjob
from app.cronjobs.user_id_check import user_id_check_cronjob
from app.message_queue_tasks.backfill_redis_relationships import (
    backfill_redis_relationships_if_needed,
)
from app.message_queue_tasks.message_queue_consumer import (
    consume_job_started_messages,
    consume_messages,
    consume_neo4j_write_messages,
    consume_nostr_upload_messages,
    consume_strfry_plugin_messages,
    wait_until_graph_db_is_populated,
)
from app.message_queue_tasks.result_queue import stop_taking
from app.neo4j_db.driver import test_neo4j_driver

# recent_transferer kept for the commented-out spawn below.
from app.nostr_event_transferer.nostr_event_transferer import (  # noqa: F401
    nostr_event_recent_transferer_cronjob,
    nostr_event_transferer,
)
from app.routers.open_ranking.errors import install_ore_error_handlers
from app.routers.router import router as main_router
from app.services.flash_webhook_service import (
    describe_rotation_state,
    validate_flash_config,
)
from app.services.nip05_service import backfill_assistant_identities
from app.services.nsec_encryption_service import bootstrap_keys
from app.services.support_notifier import drain_notifications
from app.utils.auth.auth_util import warn_if_session_secret_short
from app.utils.auth.mcp_keys import LEGACY_SIGNING_KEY_WARNING, is_legacy_pem
from app.utils.constants import DEPLOY_ENVIRONMENT_LOCAL
from app.utils.log_redaction import install_access_log_redaction, redact_path

logger = loggr.get_logger(__name__)
# The consent request id and OAuth secrets in a URL stay out of uvicorn's access
# log as out of `log_requests` below (ADR public-mcp/0001 D16).
install_access_log_redaction()

# How long a stopping server waits for a result it has already taken. Keep it
# below the deployment's termination grace period.
RESULT_DRAIN_SECONDS = 150

openapi_url = None
docs_url = None
redoc_url = None
swagger_ui_oauth2_redirect_url = None

if True:  # settings.deploy_environment == DEPLOY_ENVIRONMENT_LOCAL:
    openapi_url = "/openapi.json"
    docs_url = "/docs"
    redoc_url = "/redoc"
    swagger_ui_oauth2_redirect_url = "/docs/oauth2-redirect"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Refuse to start half-configured: booting with payments enabled but no
    # credentials looks healthy, then fails as a webhook silently rejecting every
    # delivery while payments pile up unprocessed.
    validate_flash_config(
        enabled=settings.flash_enabled,
        api_key=settings.flash_api_key,
        webhook_secret=settings.flash_webhook_secret,
        base_url=settings.flash_base_url,
        mock_enabled=settings.flash_mock_enabled,
        deploy_environment=settings.deploy_environment,
    )
    rotation = describe_rotation_state(settings.flash_webhook_secret_previous)
    if rotation:
        logger.warning(rotation)
    warn_if_session_secret_short(settings.auth_secret_key)
    if settings.mcp_enabled:
        logger.info(f"Brainstorm MCP enabled at {settings.mcp_public_url}/mcp")
        if is_legacy_pem(settings.mcp_signing_key):
            logger.warning(LEGACY_SIGNING_KEY_WARNING)

    await bootstrap_keys()
    await backfill_assistant_identities()

    # initialize admin whitelist cache and log config
    init_admin_whitelist()
    init_billing_admin_whitelist()

    # test connectivity with Neo4j
    await test_neo4j_driver()

    # one-shot backwards-compat backfill: populate Redis follow/mute/report sets
    # from Neo4j on machines whose graph DB was populated before Redis was wired in.
    await backfill_redis_relationships_if_needed()

    background = BackgroundTasks()
    background.start("ingest consumer", consume_strfry_plugin_messages())

    if settings.perform_nostr_full_sync:
        # populate the STRFRY relay
        logger.info(
            "Populating your local Brainstorm Relay. Brainstorm is deactivated until it is finished"
        )
        await nostr_event_transferer()
        logger.info(
            "Finished populating your local Brainstorm Relay!! Populating your Graph DB..."
        )

        await wait_until_graph_db_is_populated()
        logger.info("Finished populating your Graph Database!! Enjoy Brainstorm!!")
    else:
        logger.info(
            "Skipping intial nostr relay full sync... "
            "if you want to do it, modify the env variables and restart."
        )
    # start the regular update cronjob task
    # regular_update_task = asyncio.create_task(nostr_event_recent_transferer_cronjob())

    # Start the listener task
    on_sigterm(stop_taking)
    result_consumers = [
        background.start("result consumer", consume_messages()),
        background.start("TA publish consumer", consume_nostr_upload_messages()),
        background.start("score write consumer", consume_neo4j_write_messages()),
    ]
    background.start("job started consumer", consume_job_started_messages())
    background.start(
        "stale request cronjob", fail_stale_ongoing_brainstorm_requests_cronjob()
    )
    background.start("periodic GrapeRank cronjob", periodic_graperank_trigger_cronjob())
    background.start("scheduler", scheduler_cronjob())
    background.start("graph snapshot refresh cronjob", graph_snapshot_refresh_cronjob())
    billing_sync_task = background.start("billing sync cronjob", billing_sync_cronjob())
    support_diagnostics_task = background.start(
        "support diagnostics cronjob", expire_support_diagnostics_cronjob()
    )
    background.start("compromised retry cronjob", retry_compromised_zeroing_cronjob())
    background.start("MCP OAuth sweep cronjob", mcp_oauth_sweep_cronjob())
    user_id_check_task = background.start(
        "user id check cronjob", user_id_check_cronjob()
    )

    try:
        yield
    finally:
        # Graceful shutdown
        # A result already taken is finished first: the next server has done
        # its recovery and would not find it.
        stop_taking()
        await asyncio.wait(result_consumers, timeout=RESULT_DRAIN_SECONDS)
        background.cancel_all()
        await asyncio.gather(
            support_diagnostics_task, user_id_check_task, return_exceptions=True
        )
        # In-flight support notifications finish rather than being dropped.
        await drain_notifications()
        # Awaited before the clients below are closed: a cancelled reconcile can
        # still be mid-GET, and closing the shared httpx client under it would
        # surface as a spurious Flash outage during every shutdown.
        await asyncio.gather(billing_sync_task, return_exceptions=True)
        # regular_update_task.cancel()
        await flash_aclose()
        await search_relay_aclose()


app = FastAPI(
    title="brainstorm_api",
    description="",
    version="0.1.0",
    openapi_url=openapi_url,
    docs_url=docs_url,
    redoc_url=redoc_url,
    swagger_ui_oauth2_redirect_url=swagger_ui_oauth2_redirect_url,
    lifespan=lifespan,
)

origins = ["*"]
# if settings.deploy_environment != "LOCAL":
#     logger.info("Setting specific CORS origin...")
#     origins = [settings.frontend_url]

# Compress large JSON responses (e.g. /whitelisted, ~6.6MB of hex → ~3-4x smaller).
app.add_middleware(GZipMiddleware, minimum_size=1000)

logger.info("Allowing CORS...")
app.add_middleware(
    CORSMiddleware,
    allow_origins=origins,
    allow_credentials=False,  # TODO: REMOVE THIS ONCE NEEDED
    allow_methods=["*"],
    allow_headers=["*"],
    # ORE-00: browser clients must be able to read the Open Ranking error /
    # retry headers cross-origin. The MCP's: a browser-based MCP client reads
    # the sign-in challenge and the negotiated version (ADR public-mcp/0001).
    expose_headers=[
        "X-Reason",
        "Retry-After",
        "WWW-Authenticate",
        "Mcp-Protocol-Version",
        # The MCP server card's validator (ADR public-mcp/0001 D23).
        "ETag",
    ],
)

# Open Ranking error shape ({"error": ...} + X-Reason, PovComputing -> 202).
# Self-scoped to the ORE paths; every other route keeps FastAPI defaults.
install_ore_error_handlers(app)


@app.middleware(middleware_type="http")
async def log_requests(request: Request, call_next):
    idem = "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    logger.info(f"rid={idem} start request path={redact_path(request.url.path)}")
    start_time = time.time()

    response = await call_next(request)

    process_time = (time.time() - start_time) * 1000
    formatted_process_time = "{0:.2f}".format(process_time)
    logger.info(
        f"rid={idem} completed_in="
        f"{formatted_process_time}ms status_code={response.status_code}"
    )
    return response


@app.get(path="/health")
async def health_endpoint() -> int:
    return 1


app.include_router(
    router=main_router,
    prefix="",
)

if settings.deploy_environment == DEPLOY_ENVIRONMENT_LOCAL:
    add_sql_admin_panel(app)

add_pagination(app)
