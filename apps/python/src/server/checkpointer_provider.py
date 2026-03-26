"""Checkpointer provider abstraction for LangGraph persistence.

Provides a decorator-based registry so the runtime can switch between
different LangGraph checkpointer backends (e.g. Postgres, Neo4j) without
changing graph-building call sites.

The active provider is selected via the ``CHECKPOINTER_PROVIDER`` environment
variable.  When unset, defaults to ``"postgres"`` — preserving the existing
runtime behavior exactly.

Usage at runtime call sites::

    from server.checkpointer_provider import create_checkpointer

    async with create_checkpointer() as cp:
        agent = await build_graph(config, checkpointer=cp, store=st)

Registering a new provider::

    from server.checkpointer_provider import register_checkpointer_provider

    @register_checkpointer_provider("neo4j")
    @asynccontextmanager
    async def neo4j_checkpointer():
        async with AsyncNeo4jSaver.from_conn_string(...) as saver:
            yield saver
"""

from __future__ import annotations

import logging
import os
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from typing import Any

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Type aliases
# ---------------------------------------------------------------------------

# A checkpointer provider is an async context manager factory that yields
# a BaseCheckpointSaver[str] or None (when persistence is disabled).
CheckpointerFactory = Callable[[], "AsyncGenerator[Any, None]"]

# ---------------------------------------------------------------------------
# Provider registry
# ---------------------------------------------------------------------------

_providers: dict[str, CheckpointerFactory] = {}
_default_provider_name: str = "postgres"


def register_checkpointer_provider(
    name: str,
    *,
    default: bool = False,
) -> Callable[[CheckpointerFactory], CheckpointerFactory]:
    """Decorator that registers an async context manager as a checkpointer provider.

    Each provider is identified by a unique ``name`` string.  The runtime
    resolves providers by name at request time using
    :func:`create_checkpointer`.

    Args:
        name: Unique identifier for this provider (e.g. ``"postgres"``,
            ``"neo4j"``).  Must be non-empty.
        default: When ``True``, this provider becomes the fallback when
            ``CHECKPOINTER_PROVIDER`` is not set.

    Returns:
        A decorator that registers the wrapped factory and returns it
        unchanged.

    Raises:
        ValueError: If *name* is empty.

    Example::

        @register_checkpointer_provider("postgres", default=True)
        @asynccontextmanager
        async def postgres_checkpointer():
            async with AsyncPostgresSaver.from_conn_string(url) as saver:
                yield saver
    """
    if not name:
        raise ValueError("Checkpointer provider name must not be empty")

    def decorator(factory: CheckpointerFactory) -> CheckpointerFactory:
        global _default_provider_name  # noqa: PLW0603

        _providers[name] = factory
        if default:
            _default_provider_name = name
        logger.debug("Registered checkpointer provider: %s", name)
        return factory

    return decorator


def get_registered_providers() -> list[str]:
    """Return a sorted list of all registered provider names.

    Useful for diagnostics, startup logging, and error messages.

    Returns:
        Sorted list of provider name strings.
    """
    return sorted(_providers.keys())


def get_active_provider_name() -> str:
    """Return the name of the currently active checkpointer provider.

    Reads ``CHECKPOINTER_PROVIDER`` from the environment.  Falls back to
    the default provider (``"postgres"``) when the variable is unset or
    empty.

    Returns:
        The provider name string that :func:`create_checkpointer` will
        resolve.
    """
    return os.getenv("CHECKPOINTER_PROVIDER", "").strip() or _default_provider_name


def resolve_checkpointer_provider() -> CheckpointerFactory:
    """Resolve the active checkpointer provider factory.

    Looks up the provider registered under :func:`get_active_provider_name`.
    Raises immediately if the name does not match any registered provider —
    fail-fast prevents silent misconfiguration.

    Returns:
        The registered async context manager factory.

    Raises:
        ValueError: If the active provider name is not registered.
    """
    provider_name = get_active_provider_name()
    factory = _providers.get(provider_name)
    if factory is None:
        registered = get_registered_providers()
        raise ValueError(
            f"Unknown checkpointer provider {provider_name!r}. "
            f"Registered providers: {registered}"
        )
    return factory


@asynccontextmanager
async def create_checkpointer() -> AsyncGenerator[Any, None]:
    """Create a per-request checkpointer via the active provider.

    This is the **primary entry point** for runtime code.  It resolves
    the active provider and delegates to its async context manager
    factory.

    The yielded object is either a ``BaseCheckpointSaver`` instance or
    ``None`` (when the provider determines persistence is disabled).

    Example::

        async with create_checkpointer() as cp:
            agent = await build_graph(config, checkpointer=cp, store=st)
    """
    factory = resolve_checkpointer_provider()
    async with factory() as checkpointer_instance:
        logger.debug(
            "Checkpointer acquired from provider %r: %s",
            get_active_provider_name(),
            type(checkpointer_instance).__name__
            if checkpointer_instance is not None
            else "None (persistence disabled)",
        )
        yield checkpointer_instance


# ---------------------------------------------------------------------------
# Testing / reset helpers
# ---------------------------------------------------------------------------


def _reset_registry() -> None:
    """Reset the provider registry to empty state.

    .. warning::
        This is intended **only** for test teardown.  Do not call in
        production code.
    """
    global _default_provider_name  # noqa: PLW0603
    _providers.clear()
    _default_provider_name = "postgres"


# ---------------------------------------------------------------------------
# Eager registration of built-in providers
# ---------------------------------------------------------------------------
# Importing ``server.database`` triggers the
# ``@register_checkpointer_provider("postgres", default=True)`` decorator
# on ``database.checkpointer()``.  This must happen at module load time so
# that any code importing ``create_checkpointer`` from this module always
# finds the default Postgres provider already registered — even if nothing
# else has imported ``server.database`` yet in the current process.

import server.database as _database_module  # noqa: E402, F401
import server.neo4j_checkpointer as _neo4j_module  # noqa: E402, F401
