"""Neo4j checkpointer provider for LangGraph persistence.

Registers a ``"neo4j"`` checkpointer provider that uses
``AsyncNeo4jSaver`` from the ``langgraph-checkpoint-neo4j`` package.
This is a drop-in alternative to the default Postgres checkpointer —
switch by setting ``CHECKPOINTER_PROVIDER=neo4j``.

The provider reads connection details from environment variables:

* ``NEO4J_URI`` — bolt connection URI (e.g. ``bolt://localhost:7687``)
* ``NEO4J_USERNAME`` — authentication username (default: ``neo4j``)
* ``NEO4J_PASSWORD`` — authentication password

When ``NEO4J_URI`` is not set the provider yields ``None``, matching the
Postgres provider's behavior when ``DATABASE_URL`` is absent.

Usage::

    # Set environment variables:
    #   CHECKPOINTER_PROVIDER=neo4j
    #   NEO4J_URI=bolt://localhost:7687
    #   NEO4J_USERNAME=neo4j
    #   NEO4J_PASSWORD=password

    # Then use the standard runtime entry point — no code changes needed:
    from server.checkpointer_provider import create_checkpointer

    async with create_checkpointer() as cp:
        agent = await build_graph(config, checkpointer=cp, store=st)

Schema setup:
    The provider calls ``await saver.setup()`` on each request to ensure
    Neo4j indexes and constraints exist.  This is **idempotent** — the
    ``AsyncNeo4jSaver`` tracks applied migrations via
    ``CheckpointMigration`` nodes and skips already-applied versions.

.. note::
    Requires the ``langgraph-checkpoint-neo4j`` package::

        uv add langgraph-checkpoint-neo4j
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

from server.checkpointer_provider import register_checkpointer_provider

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module-level state — mirrors server.database pattern
# ---------------------------------------------------------------------------

_neo4j_uri: str | None = None
_neo4j_auth: tuple[str, str] | None = None
_initialized: bool = False


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


async def initialize_neo4j() -> bool:
    """Initialise Neo4j persistence: probe connectivity, create indexes.

    Reads ``NEO4J_URI``, ``NEO4J_USERNAME``, and ``NEO4J_PASSWORD`` from
    the application config.  When the URI is empty the function returns
    ``False`` and the server continues without Neo4j persistence.

    On success the ``neo4j`` checkpointer provider is ready for use.

    Returns:
        ``True`` when Neo4j is connected and ready, ``False`` otherwise.
    """
    global _neo4j_uri, _neo4j_auth, _initialized  # noqa: PLW0603

    from server.config import get_config

    config = get_config()

    if not config.neo4j.is_configured:
        logger.info("NEO4J_URI not set — Neo4j checkpointer disabled")
        return False

    neo4j_uri = config.neo4j.uri
    neo4j_auth = config.neo4j.auth

    try:
        await _probe_and_setup(neo4j_uri, neo4j_auth)

        _neo4j_uri = neo4j_uri
        _neo4j_auth = neo4j_auth
        _initialized = True
        logger.info(
            "Neo4j checkpointer initialised (uri=%s, user=%s)",
            neo4j_uri,
            neo4j_auth[0],
        )
    except Exception:
        logger.exception("Failed to connect to Neo4j — Neo4j checkpointer disabled")
        _neo4j_uri = None
        _neo4j_auth = None
        _initialized = False
        return False

    return True


async def shutdown_neo4j() -> None:
    """Reset Neo4j state.

    Safe to call even when Neo4j was never initialised.
    No persistent connections or pools to close — everything is per-request.
    """
    global _neo4j_uri, _neo4j_auth, _initialized  # noqa: PLW0603
    _neo4j_uri = None
    _neo4j_auth = None
    _initialized = False
    logger.info("Neo4j checkpointer state reset")


# ---------------------------------------------------------------------------
# Accessors
# ---------------------------------------------------------------------------


def is_neo4j_enabled() -> bool:
    """Return ``True`` when Neo4j has been successfully initialised."""
    return _initialized


def get_neo4j_uri() -> str | None:
    """Return the validated Neo4j URI, or ``None`` when Neo4j is disabled."""
    return _neo4j_uri


# ---------------------------------------------------------------------------
# Provider registration
# ---------------------------------------------------------------------------


@register_checkpointer_provider("neo4j")
@asynccontextmanager
async def neo4j_checkpointer() -> AsyncGenerator[Any, None]:
    """Create a per-request ``AsyncNeo4jSaver`` via ``from_conn_string``.

    Uses the same per-request lifecycle pattern as the Postgres provider:
    each call creates a fresh Neo4j driver on the current event loop and
    closes it when the context manager exits.

    Yields ``None`` when Neo4j is not configured or initialisation failed.

    Example::

        async with neo4j_checkpointer() as cp:
            agent = await build_graph(config, checkpointer=cp)
    """
    if not _neo4j_uri or not _neo4j_auth:
        # Log a warning when this provider is the active choice but isn't
        # initialised — helps operators spot silent degradation.
        import os

        requested = os.getenv("CHECKPOINTER_PROVIDER", "").strip().lower()
        if requested == "neo4j":
            logger.warning(
                "Neo4j checkpointer requested (CHECKPOINTER_PROVIDER=neo4j) "
                "but not initialised — yielding None (no persistence). "
                "Check NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD."
            )
        yield None
        return

    from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver

    async with AsyncNeo4jSaver.from_conn_string(_neo4j_uri, auth=_neo4j_auth) as saver:
        yield saver


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


async def _probe_and_setup(neo4j_uri: str, neo4j_auth: tuple[str, str]) -> None:
    """Probe Neo4j connectivity and run idempotent schema setup.

    Creates a temporary ``AsyncNeo4jSaver``, calls ``setup()`` to ensure
    indexes and constraints exist, then closes the driver.

    Raises:
        Exception: If Neo4j is unreachable or setup fails.
    """
    from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver

    async with AsyncNeo4jSaver.from_conn_string(neo4j_uri, auth=neo4j_auth) as saver:
        await saver.setup()
    logger.info("Neo4j checkpointer indexes and constraints ready")
