"""Secrets that ride in a URL, kept out of the logs (ADR public-mcp/0001 D16).

The consent page reads `GET /oauth/requests/{id}`, and that id is the request's
only secret (whoever holds it can read the request, and a signed-in person can
decide it). The request logger (`app.core.request_log.LogRequests`) and uvicorn's access
log both write the path, so both go through `redact_path`, which also blanks
the values of OAuth parameters that are secrets or bind one (`code`, `state`,
the request id, tokens) wherever a client put them in a query.
"""

import logging
import re

REDACTED = "[redacted]"
_CONSENT_REQUEST = re.compile(r"(/oauth/requests/)[^/?#\s]+")
_SECRET_PARAMS = re.compile(
    r"([?&](?:code|state|request|code_verifier|refresh_token|access_token|token)=)"
    r"[^&#\s]*"
)


def redact_path(path: str) -> str:
    """`path` (with or without its query) with the consent request id and any
    secret parameter's value replaced by `[redacted]`."""
    path = _CONSENT_REQUEST.sub(rf"\g<1>{REDACTED}", path)
    return _SECRET_PARAMS.sub(rf"\g<1>{REDACTED}", path)


def redact_access_log(record: logging.LogRecord) -> bool:
    """A filter for uvicorn's access log, whose arguments are (client, method,
    path with query, HTTP version, status). Never drops a line."""
    args = record.args
    if isinstance(args, tuple) and len(args) == 5 and isinstance(args[2], str):
        record.args = (args[0], args[1], redact_path(args[2]), args[3], args[4])
    return True


def install_access_log_redaction() -> None:
    """Filter uvicorn's own access logger. It is uvicorn's (configured before
    the app is imported, so the filter added here stays), not one of ours,
    hence stdlib `logging` rather than `loggr`."""
    access = logging.getLogger("uvicorn.access")
    if redact_access_log not in access.filters:
        access.addFilter(redact_access_log)
