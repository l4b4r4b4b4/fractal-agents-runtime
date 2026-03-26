"""Main Robyn application entry point.

This module provides the Robyn web server for the OAP LangGraph Tools Agent.
It implements a LangGraph-compatible API for Open Agent Platform compatibility.

The startup guard and health-data builder are extracted as module-level
functions so they can be unit-tested without starting the Robyn server.
"""

import json
import logging
import os
import re

# ---------------------------------------------------------------------------
# Logging — configure BEFORE any other imports so all loggers inherit the level.
# Set LOG_LEVEL=DEBUG in .env or environment for full request tracing.
# ---------------------------------------------------------------------------
logging.basicConfig(
    level=getattr(logging, os.getenv("LOG_LEVEL", "INFO").upper(), logging.INFO),
    format="%(asctime)s %(levelname)-8s [%(name)s] %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S",
)

from robyn import Request, Robyn
from robyn.openapi import OpenAPI, OpenAPIInfo

# Import tracing module early so LANGCHAIN_TRACING_V2 is set before
# any LangChain code is loaded.
from infra.prompts import seed_default_prompts
from infra.tracing import (
    initialize_langfuse,
    is_langfuse_enabled,
    shutdown_langfuse,
)

from server.auth import auth_middleware, log_auth_status
from server.config import get_config
from server.database import (
    initialize_database,
    is_postgres_enabled,
    shutdown_database,
)
from server.neo4j_checkpointer import (
    initialize_neo4j,
    is_neo4j_enabled,
    shutdown_neo4j,
)
from server.models import HealthResponse, ServiceInfoResponse
from server.openapi_spec import (
    API_DESCRIPTION,
    API_TITLE,
    API_VERSION,
    get_openapi_spec,
)
from server.routes import (
    register_assistant_routes,
    register_cron_routes,
    register_hardware_key_routes,
    register_run_routes,
    register_stream_routes,
    register_thread_routes,
)
from server.routes.a2a import register_a2a_routes
from server.routes.mcp import register_mcp_routes
from server.routes.metrics import register_metrics_routes
from server.routes.store import register_store_routes

logger = logging.getLogger(__name__)

# Pre-compiled pattern for extracting well-known UUIDs from request paths.
# Matches path segments that look like UUIDs (with or without dashes) directly
# after known resource names.
_PATH_ID_PATTERN = re.compile(
    r"/(?P<resource>assistants|threads|runs)/(?P<id>[0-9a-fA-F-]{8,36})"
)

# Keys whose values must never appear in debug logs.
_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "api_key",
        "apikey",
        "api-key",
        "token",
        "secret",
        "password",
        "credential",
    }
)

# Create custom OpenAPI configuration
openapi_info = OpenAPIInfo(
    title=API_TITLE,
    version=API_VERSION,
    description=API_DESCRIPTION,
)
openapi = OpenAPI(info=openapi_info)

# Override with our complete custom spec
openapi.openapi_spec = get_openapi_spec()
openapi.openapi_file_override = True

# Create the Robyn application with custom OpenAPI
app = Robyn(__file__, openapi=openapi)


# ---------------------------------------------------------------------------
# Lifecycle hooks
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Extracted helpers — testable without starting Robyn
# ---------------------------------------------------------------------------


def check_provider_startup(neo4j_enabled: bool) -> None:
    """Raise if the operator requested Neo4j but initialisation failed.

    This is the fail-fast guard that prevents the server from silently
    degrading to an in-memory / None checkpointer when the operator has
    explicitly set ``CHECKPOINTER_PROVIDER=neo4j``.

    Args:
        neo4j_enabled: The return value of ``initialize_neo4j()``.

    Raises:
        RuntimeError: When ``CHECKPOINTER_PROVIDER=neo4j`` but
            *neo4j_enabled* is ``False``.
    """
    if neo4j_enabled:
        return
    requested_provider = os.getenv("CHECKPOINTER_PROVIDER", "").strip().lower()
    if requested_provider == "neo4j":
        msg = (
            "CHECKPOINTER_PROVIDER=neo4j but Neo4j failed to initialise. "
            "Check NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD and Neo4j "
            "connectivity. The server cannot start with a broken "
            "explicitly-requested checkpointer provider."
        )
        logger.critical(msg)
        raise RuntimeError(msg)


def build_health_data(
    postgres_enabled: bool,
    neo4j_enabled: bool,
) -> dict[str, str]:
    """Build the persistence portion of the ``/health`` response.

    Returns a dict with ``store``, ``checkpointer``, and ``persistence``
    keys.  In a mixed deployment the composite ``persistence`` label
    shows both backends (e.g. ``"postgres+neo4j"``).

    Args:
        postgres_enabled: Whether Postgres is connected.
        neo4j_enabled: Whether Neo4j is connected.

    Returns:
        Dict with ``store``, ``checkpointer``, and ``persistence`` keys.
    """
    store_backend = "postgres" if postgres_enabled else "in-memory"

    if neo4j_enabled:
        checkpointer_backend = "neo4j"
    elif postgres_enabled:
        checkpointer_backend = "postgres"
    else:
        checkpointer_backend = "none"

    if store_backend == "in-memory" and checkpointer_backend == "none":
        persistence = "in-memory"
    elif store_backend == "postgres" and checkpointer_backend == "postgres":
        persistence = "postgres"
    else:
        persistence = f"{store_backend}+{checkpointer_backend}"

    return {
        "store": store_backend,
        "checkpointer": checkpointer_backend,
        "persistence": persistence,
    }


@app.startup_handler
async def on_startup() -> None:
    """Initialise Postgres persistence, Langfuse tracing, and optional agent sync."""
    database_enabled = await initialize_database()
    if database_enabled:
        logger.info("Robyn startup: Postgres persistence enabled")
    else:
        logger.info("Robyn startup: running with in-memory storage")

    neo4j_enabled = await initialize_neo4j()
    if neo4j_enabled:
        logger.info("Robyn startup: Neo4j checkpointer enabled")
    else:
        check_provider_startup(neo4j_enabled)

    if initialize_langfuse():
        logger.info("Robyn startup: Langfuse tracing enabled")
        # Auto-create any missing prompts in Langfuse so users have
        # something to iterate on in the UI from the very first deploy.
        # Import graphs to trigger their register_default_prompt() calls.
        import graphs.react_agent.agent  # noqa: F401 — registration side-effect
        import graphs.research_agent.prompts  # noqa: F401 — registration side-effect

        seeded = seed_default_prompts()
        if seeded:
            logger.info("Robyn startup: seeded %d prompt(s) in Langfuse", seeded)
    else:
        logger.info("Robyn startup: Langfuse tracing disabled (not configured)")

    log_auth_status()

    # -----------------------------------------------------------------------
    # Startup agent sync REMOVED (Goal 43).
    #
    # Automatic boot sync is a multi-tenancy anti-pattern — the runtime
    # should not decide at boot time which agents to load. Agent instances
    # are created on-demand via lazy_sync_agent() when the platform or a
    # user triggers it (e.g. opening a chat, visiting the agents page).
    #
    # The building blocks remain in server.agent_sync:
    #   - lazy_sync_agent()          → on-demand sync with TTL cache
    #   - sync_single_agent()        → create/update one assistant
    #   - fetch_active_agents(scope) → batch query for admin/status API
    #   - fetch_active_agent_by_id() → single agent lookup
    #
    # The env var AGENT_SYNC_SCOPE is no longer read at startup.
    # -----------------------------------------------------------------------


@app.shutdown_handler
async def on_shutdown() -> None:
    """Reset database state and close Langfuse client gracefully."""
    shutdown_langfuse()
    await shutdown_neo4j()
    await shutdown_database()
    logger.info("Robyn shutdown: database and tracing resources released")


# ---------------------------------------------------------------------------
# Debug request logging middleware — registered BEFORE auth so every
# request is logged, including those rejected by auth.
#
# At INFO:  one-line summary (method, path, extracted IDs)
# At DEBUG: full request details (headers, body) with sensitive values masked
# ---------------------------------------------------------------------------


async def log_request(request: Request) -> Request:
    """Log incoming requests at DEBUG level for development/integration tracing.

    Extracted as a standalone async function so it can be tested independently
    of Robyn's ``@app.before_request()`` decorator (which consumes the function
    and returns ``None``).
    """
    if not logger.isEnabledFor(logging.DEBUG):
        return request

    # Extract path — handle Robyn's URL object variations
    if hasattr(request, "url"):
        url = request.url
        path = url.path if hasattr(url, "path") else str(url).split("?")[0]
    else:
        path = "/"

    method = request.method if hasattr(request, "method") else "?"

    # Extract well-known resource IDs from the path
    ids = {m.group("resource"): m.group("id") for m in _PATH_ID_PATTERN.finditer(path)}
    id_parts = " ".join(f"{resource}_id={rid}" for resource, rid in ids.items())

    # Content length (may not be present on all requests)
    content_length = (
        request.headers.get("content-length")
        or request.headers.get("Content-Length")
        or "-"
    )

    # One-line summary
    logger.debug(
        "▶ %s %s %scontent_length=%s",
        method,
        path,
        f"{id_parts} " if id_parts else "",
        content_length,
    )

    # Full body at DEBUG (only for methods that typically have a body)
    if method in ("POST", "PUT", "PATCH"):
        try:
            raw_body = request.body if hasattr(request, "body") else None
            if raw_body:
                body_str = (
                    raw_body
                    if isinstance(raw_body, str)
                    else raw_body.decode("utf-8", errors="replace")
                )
                if len(body_str) <= 4096:
                    # Try to parse as JSON for pretty-printing and masking
                    try:
                        body_obj = json.loads(body_str)
                        _mask_sensitive(body_obj)
                        logger.debug("  body: %s", json.dumps(body_obj, default=str))
                    except (json.JSONDecodeError, TypeError):
                        logger.debug("  body (raw): %s", body_str[:2048])
                else:
                    logger.debug("  body: <%d bytes, truncated>", len(body_str))
        except Exception:
            pass  # Never fail the request because of debug logging

    return request


@app.before_request()
async def request_logging_middleware(request: Request) -> Request:
    """Robyn before-request hook — delegates to :func:`log_request`."""
    return await log_request(request)


def _is_sensitive_key(key: str) -> bool:
    """Check if a key name contains any sensitive keyword (substring match).

    This catches keys like ``OPENAI_API_KEY``, ``custom_api_key``,
    ``x-auth-token``, etc. — not just exact matches.
    """
    lower = key.lower()
    return any(sensitive in lower for sensitive in _SENSITIVE_KEYS)


def _mask_sensitive(obj: object, _depth: int = 0) -> None:
    """Recursively mask values of sensitive keys in a dict/list, in-place.

    Handles nested structures up to depth 5 to avoid pathological payloads.
    """
    if _depth > 5:
        return
    if isinstance(obj, dict):
        for key in obj:
            if isinstance(key, str) and _is_sensitive_key(key):
                obj[key] = "***"
            else:
                _mask_sensitive(obj[key], _depth + 1)
    elif isinstance(obj, list):
        for item in obj:
            _mask_sensitive(item, _depth + 1)


# Register authentication middleware using decorator pattern
@app.before_request()
async def middleware_wrapper(request):
    """Wrap auth middleware for Robyn's decorator pattern."""
    return await auth_middleware(request)


# Register API routes
register_assistant_routes(app)
register_thread_routes(app)
register_run_routes(app)
register_stream_routes(app)
register_metrics_routes(app)
register_store_routes(app)
register_mcp_routes(app)
register_cron_routes(app)
register_hardware_key_routes(app)
register_a2a_routes(app)


# ============================================================================
# Health & Info Endpoints
# ============================================================================


@app.get("/health")
async def health() -> dict:
    """Health check endpoint (public - no auth required).

    Returns:
        JSON response with status "ok" and persistence information.

    In a mixed deployment (store on Postgres, checkpointer on Neo4j) the
    response distinguishes the two layers::

        {
          "status": "ok",
          "store": "postgres",
          "checkpointer": "neo4j",
          "persistence": "postgres+neo4j"
        }
    """
    response = HealthResponse()
    data = response.model_dump()
    data.update(build_health_data(is_postgres_enabled(), is_neo4j_enabled()))
    return data


@app.get("/ok")
async def ok() -> dict:
    """LangGraph-style health check endpoint (public - no auth required).

    Returns:
        JSON response with {"ok": true} matching LangGraph API shape.
    """
    return {"ok": True}


@app.get("/")
async def root() -> dict:
    """Root endpoint with service information (public - no auth required).

    Returns:
        JSON response with service name, runtime, and version.
    """
    response = ServiceInfoResponse()
    return response.model_dump()


@app.get("/info")
async def info() -> dict:
    """Detailed service information endpoint (public - no auth required).

    Returns LangGraph-compatible service information including:
    - Version and build info
    - Capability flags
    - Available graphs
    - Runtime details

    Returns:
        JSON response with service details and configuration status.
    """
    import os
    import subprocess
    from datetime import datetime

    config = get_config()

    # Try to get git commit hash
    commit_hash = "unknown"
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            commit_hash = result.stdout.strip()
    except Exception:
        pass

    # Get build date from environment or use current date
    build_date = os.getenv("BUILD_DATE", datetime.now().strftime("%Y-%m-%d"))

    return {
        # Core identification
        "service": "oap-langgraph-tools-agent",
        "runtime": "robyn",
        "version": "0.1.0",
        # Build information
        "build": {
            "commit": commit_hash,
            "date": build_date,
            "python": os.sys.version.split()[0],
        },
        # Capability flags (what features are available)
        "capabilities": {
            "streaming": True,  # SSE streaming supported
            "store": True,  # Store API supported
            "crons": True,  # Cron jobs (scheduled runs) implemented
            "a2a": True,  # Agent-to-Agent protocol implemented
            "mcp": True,  # MCP endpoints implemented
            "metrics": True,  # Prometheus metrics available
            "persistence": is_postgres_enabled() or is_neo4j_enabled(),
            "store_backend": "postgres" if is_postgres_enabled() else "in-memory",
            "checkpointer": "neo4j"
            if is_neo4j_enabled()
            else ("postgres" if is_postgres_enabled() else "none"),
            "tracing": is_langfuse_enabled(),  # Langfuse tracing
        },
        # Available agent graphs
        "graphs": ["agent", "research_agent"],
        # Configuration status
        "config": {
            "supabase_configured": config.supabase.is_configured,
            "llm_configured": bool(
                config.llm.openai_api_key or config.llm.openai_api_base
            ),
            "postgres_configured": config.database.is_configured,
            "postgres_connected": is_postgres_enabled(),
            "neo4j_configured": config.neo4j.is_configured,
            "neo4j_connected": is_neo4j_enabled(),
        },
        # Tier completion status
        "tiers": {
            "tier1": True,  # Core CRUD + Streaming
            "tier2": True,  # Search/Count/List
            "tier3": True,  # Metrics + Store + Crons + A2A + MCP
        },
    }


# ============================================================================
# Main Entry Point
# ============================================================================


def main() -> None:
    """Start the Robyn server."""
    config = get_config()
    print(f"Starting Robyn server on {config.server.host}:{config.server.port}")
    app.start(
        host=config.server.host,
        port=config.server.port,
    )


if __name__ == "__main__":
    main()
