# Keep in sync with
# brainstorm_graperank_algorithm/src/main/java/com/nosfabrica/graperank/exceptions/ErrorCode.java
from enum import Enum


class ErrorCode(str, Enum):
    # Server's job payload was malformed - missing fields, bad types, or
    # unparseable graperank_params.
    MALFORMED_PARAMS = "MALFORMED_PARAMS"

    # Observer has no (or too few) eligible users in the graph; algorithm has nothing to score.
    NO_ELIGIBLE_USERS = "NO_ELIGIBLE_USERS"

    # Algorithm hit a relationship type it doesn't handle (graph data anomaly).
    UNKNOWN_RELATIONSHIP = "UNKNOWN_RELATIONSHIP"

    # Any Neo4j driver error - unavailable, auth, bad cypher, transient, etc.
    NEO4J_ERROR = "NEO4J_ERROR"

    # Unclassified RuntimeException from the algorithm path - likely a bug.
    ALGORITHM_EXCEPTION = "ALGORITHM_EXCEPTION"

    # The worker running the job was lost (restart, crash, OOM) too many times;
    # the worker's job lease stopped re-queuing it.
    WORKER_LOST = "WORKER_LOST"

    # The Observer's own key is marked compromised (compromised_pubkey): the worker
    # refuses its run. The server doesn't queue one; this catches a run queued
    # before the marking.
    COMPROMISED_OBSERVER = "COMPROMISED_OBSERVER"

    # The request names an algorithm the worker that took it does not serve.
    UNKNOWN_ALGORITHM = "UNKNOWN_ALGORITHM"

    # Python-only: the run's stored result payload was gone (evicted/expired) or
    # its consumer kept dying, so this stage never processed it.
    RESULT_PAYLOAD_LOST = "RESULT_PAYLOAD_LOST"

    # Python-only: the Observer changed algorithm while this run was in flight;
    # its result was neither stored nor published.
    SUPERSEDED_ALGORITHM = "SUPERSEDED_ALGORITHM"

    # Python-only sentinel: code received from Java is not in this enum (Python lagging Java).
    UNKNOWN = "UNKNOWN"
