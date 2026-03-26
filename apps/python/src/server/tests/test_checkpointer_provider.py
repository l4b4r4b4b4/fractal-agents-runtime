"""Tests for the checkpointer provider abstraction.

Covers provider registration, resolution, default behavior, environment-based
switching, error paths, and the per-request ``create_checkpointer()`` entry
point.

These tests do NOT require a running Postgres or Neo4j instance — all
providers are mocked async context managers.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import Any
from collections.abc import AsyncGenerator

import pytest

from server.checkpointer_provider import (
    _reset_registry,
    create_checkpointer,
    get_active_provider_name,
    get_registered_providers,
    register_checkpointer_provider,
    resolve_checkpointer_provider,
)


# ---------------------------------------------------------------------------
# Helpers — fake checkpointer providers for testing
# ---------------------------------------------------------------------------


class FakePostgresCheckpointer:
    """Stub that stands in for AsyncPostgresSaver in tests."""

    name = "fake-postgres"


class FakeNeo4jCheckpointer:
    """Stub that stands in for AsyncNeo4jSaver in tests."""

    name = "fake-neo4j"


@asynccontextmanager
async def fake_postgres_provider() -> AsyncGenerator[FakePostgresCheckpointer, None]:
    """Fake Postgres provider that yields a stub checkpointer."""
    yield FakePostgresCheckpointer()


@asynccontextmanager
async def fake_neo4j_provider() -> AsyncGenerator[FakeNeo4jCheckpointer, None]:
    """Fake Neo4j provider that yields a stub checkpointer."""
    yield FakeNeo4jCheckpointer()


@asynccontextmanager
async def disabled_provider() -> AsyncGenerator[None, None]:
    """Provider that yields None (persistence disabled)."""
    yield None


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clean_registry():
    """Reset the provider registry before and after each test.

    After each test, re-registers the Postgres provider so that other
    test modules (e.g. ``test_streams.py``) that rely on the default
    provider being available are not broken by registry cleanup.
    """
    _reset_registry()
    yield
    _reset_registry()
    # Re-register the built-in Postgres provider that was installed at
    # module-load time by ``server.database``.  Without this, tests that
    # run after this file would find an empty registry because Python
    # does not re-execute module-level code on subsequent imports.
    import server.database

    register_checkpointer_provider("postgres", default=True)(
        server.database.checkpointer
    )


# ---------------------------------------------------------------------------
# Tests — register_checkpointer_provider
# ---------------------------------------------------------------------------


class TestRegisterCheckpointerProvider:
    """Tests for the ``register_checkpointer_provider`` decorator."""

    def test_register_single_provider(self):
        """A single provider can be registered by name."""
        register_checkpointer_provider("postgres")(fake_postgres_provider)
        assert "postgres" in get_registered_providers()

    def test_register_multiple_providers(self):
        """Multiple providers can be registered under different names."""
        register_checkpointer_provider("postgres")(fake_postgres_provider)
        register_checkpointer_provider("neo4j")(fake_neo4j_provider)
        assert get_registered_providers() == ["neo4j", "postgres"]

    def test_register_returns_original_factory(self):
        """The decorator returns the original factory unchanged."""
        result = register_checkpointer_provider("test")(fake_postgres_provider)
        assert result is fake_postgres_provider

    def test_register_with_default_flag(self):
        """Setting ``default=True`` changes the default provider name."""
        register_checkpointer_provider("neo4j", default=True)(fake_neo4j_provider)
        assert get_active_provider_name() == "neo4j"

    def test_register_overwrite_same_name(self):
        """Re-registering under the same name replaces the factory."""
        register_checkpointer_provider("backend")(fake_postgres_provider)
        register_checkpointer_provider("backend")(fake_neo4j_provider)
        assert len(get_registered_providers()) == 1
        assert "backend" in get_registered_providers()

    def test_register_empty_name_raises(self):
        """An empty provider name raises ValueError immediately."""
        with pytest.raises(ValueError, match="must not be empty"):
            register_checkpointer_provider("")

    def test_register_decorator_syntax(self):
        """The decorator works with standard ``@decorator`` syntax."""

        @register_checkpointer_provider("decorated")
        @asynccontextmanager
        async def my_provider() -> AsyncGenerator[Any, None]:
            yield "decorated-value"

        assert "decorated" in get_registered_providers()

    def test_default_flag_last_wins(self):
        """The last provider registered with ``default=True`` wins."""
        register_checkpointer_provider("first", default=True)(fake_postgres_provider)
        register_checkpointer_provider("second", default=True)(fake_neo4j_provider)
        assert get_active_provider_name() == "second"


# ---------------------------------------------------------------------------
# Tests — get_registered_providers
# ---------------------------------------------------------------------------


class TestGetRegisteredProviders:
    """Tests for ``get_registered_providers()``."""

    def test_empty_after_reset(self):
        """Returns an empty list when no providers are registered."""
        assert get_registered_providers() == []

    def test_sorted_alphabetically(self):
        """Returned list is sorted alphabetically."""
        register_checkpointer_provider("zebra")(fake_postgres_provider)
        register_checkpointer_provider("alpha")(fake_neo4j_provider)
        assert get_registered_providers() == ["alpha", "zebra"]


# ---------------------------------------------------------------------------
# Tests — get_active_provider_name
# ---------------------------------------------------------------------------


class TestGetActiveProviderName:
    """Tests for ``get_active_provider_name()``."""

    def test_default_is_postgres(self):
        """Default provider name is 'postgres' when env var is unset."""
        assert get_active_provider_name() == "postgres"

    def test_reads_from_environment(self, monkeypatch):
        """Reads CHECKPOINTER_PROVIDER from the environment."""
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")
        assert get_active_provider_name() == "neo4j"

    def test_strips_whitespace(self, monkeypatch):
        """Strips whitespace from the environment variable value."""
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "  neo4j  ")
        assert get_active_provider_name() == "neo4j"

    def test_empty_env_var_falls_back_to_default(self, monkeypatch):
        """An empty CHECKPOINTER_PROVIDER falls back to the default."""
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "")
        assert get_active_provider_name() == "postgres"

    def test_whitespace_only_env_var_falls_back_to_default(self, monkeypatch):
        """A whitespace-only CHECKPOINTER_PROVIDER falls back to the default."""
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "   ")
        assert get_active_provider_name() == "postgres"

    def test_respects_custom_default(self):
        """Respects a custom default set via ``default=True``."""
        register_checkpointer_provider("custom", default=True)(fake_neo4j_provider)
        assert get_active_provider_name() == "custom"

    def test_env_var_overrides_custom_default(self, monkeypatch):
        """CHECKPOINTER_PROVIDER env var takes precedence over custom default."""
        register_checkpointer_provider("custom", default=True)(fake_neo4j_provider)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "other")
        assert get_active_provider_name() == "other"


# ---------------------------------------------------------------------------
# Tests — resolve_checkpointer_provider
# ---------------------------------------------------------------------------


class TestResolveCheckpointerProvider:
    """Tests for ``resolve_checkpointer_provider()``."""

    def test_resolves_registered_provider(self):
        """Returns the factory for a registered provider."""
        register_checkpointer_provider("postgres", default=True)(fake_postgres_provider)
        factory = resolve_checkpointer_provider()
        assert factory is fake_postgres_provider

    def test_resolves_by_env_var(self, monkeypatch):
        """Resolves the provider specified by CHECKPOINTER_PROVIDER."""
        register_checkpointer_provider("postgres")(fake_postgres_provider)
        register_checkpointer_provider("neo4j")(fake_neo4j_provider)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")
        factory = resolve_checkpointer_provider()
        assert factory is fake_neo4j_provider

    def test_unknown_provider_raises_value_error(self):
        """Raises ValueError when the active provider name is not registered."""
        # No providers registered, default is "postgres"
        with pytest.raises(ValueError, match="Unknown checkpointer provider"):
            resolve_checkpointer_provider()

    def test_error_message_includes_registered_providers(self):
        """The ValueError message lists the registered provider names."""
        register_checkpointer_provider("alpha")(fake_postgres_provider)
        register_checkpointer_provider("beta")(fake_neo4j_provider)
        # Default is "postgres" which is not registered under that name here
        with pytest.raises(ValueError, match="alpha") as exc_info:
            resolve_checkpointer_provider()
        error_message = str(exc_info.value)
        assert "beta" in error_message
        assert "postgres" in error_message  # the unknown name

    def test_unknown_env_var_provider_raises(self, monkeypatch):
        """Raises ValueError when CHECKPOINTER_PROVIDER names a non-existent provider."""
        register_checkpointer_provider("postgres", default=True)(fake_postgres_provider)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "nonexistent")
        with pytest.raises(ValueError, match="nonexistent"):
            resolve_checkpointer_provider()


# ---------------------------------------------------------------------------
# Tests — create_checkpointer (async context manager entry point)
# ---------------------------------------------------------------------------


class TestCreateCheckpointer:
    """Tests for the ``create_checkpointer()`` async context manager."""

    @pytest.mark.asyncio
    async def test_yields_checkpointer_from_default_provider(self):
        """Yields the checkpointer instance from the default provider."""
        register_checkpointer_provider("postgres", default=True)(fake_postgres_provider)
        async with create_checkpointer() as checkpointer_instance:
            assert isinstance(checkpointer_instance, FakePostgresCheckpointer)
            assert checkpointer_instance.name == "fake-postgres"

    @pytest.mark.asyncio
    async def test_yields_none_when_persistence_disabled(self):
        """Yields None when the provider indicates persistence is disabled."""
        register_checkpointer_provider("postgres", default=True)(disabled_provider)
        async with create_checkpointer() as checkpointer_instance:
            assert checkpointer_instance is None

    @pytest.mark.asyncio
    async def test_switches_provider_via_env_var(self, monkeypatch):
        """Switches to a different provider via CHECKPOINTER_PROVIDER env var."""
        register_checkpointer_provider("postgres", default=True)(fake_postgres_provider)
        register_checkpointer_provider("neo4j")(fake_neo4j_provider)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")
        async with create_checkpointer() as checkpointer_instance:
            assert isinstance(checkpointer_instance, FakeNeo4jCheckpointer)
            assert checkpointer_instance.name == "fake-neo4j"

    @pytest.mark.asyncio
    async def test_raises_for_unregistered_provider(self):
        """Raises ValueError when no provider is registered for the active name."""
        with pytest.raises(ValueError, match="Unknown checkpointer provider"):
            async with create_checkpointer() as _:
                pass  # pragma: no cover

    @pytest.mark.asyncio
    async def test_context_manager_cleanup(self):
        """The provider's context manager cleanup runs on exit."""
        cleanup_called = False

        @register_checkpointer_provider("tracked", default=True)
        @asynccontextmanager
        async def tracked_provider() -> AsyncGenerator[str, None]:
            nonlocal cleanup_called
            yield "checkpointer-value"
            cleanup_called = True

        async with create_checkpointer() as value:
            assert value == "checkpointer-value"
            assert not cleanup_called  # not yet — still inside context

        assert cleanup_called  # cleanup ran on exit

    @pytest.mark.asyncio
    async def test_context_manager_cleanup_on_exception(self):
        """The provider's context manager cleanup runs even on exception."""
        cleanup_called = False

        @register_checkpointer_provider("tracked", default=True)
        @asynccontextmanager
        async def tracked_provider() -> AsyncGenerator[str, None]:
            nonlocal cleanup_called
            try:
                yield "value"
            finally:
                cleanup_called = True

        with pytest.raises(RuntimeError, match="boom"):
            async with create_checkpointer() as _:
                raise RuntimeError("boom")

        assert cleanup_called

    @pytest.mark.asyncio
    async def test_multiple_sequential_acquisitions(self):
        """Multiple sequential create_checkpointer() calls work independently."""
        call_count = 0

        @register_checkpointer_provider("counting", default=True)
        @asynccontextmanager
        async def counting_provider() -> AsyncGenerator[int, None]:
            nonlocal call_count
            call_count += 1
            yield call_count

        async with create_checkpointer() as first:
            assert first == 1

        async with create_checkpointer() as second:
            assert second == 2

        assert call_count == 2


# ---------------------------------------------------------------------------
# Tests — _reset_registry
# ---------------------------------------------------------------------------


class TestResetRegistry:
    """Tests for the ``_reset_registry()`` test helper."""

    def test_clears_all_providers(self):
        """_reset_registry() removes all registered providers."""
        register_checkpointer_provider("one")(fake_postgres_provider)
        register_checkpointer_provider("two")(fake_neo4j_provider)
        assert len(get_registered_providers()) == 2
        _reset_registry()
        assert get_registered_providers() == []

    def test_resets_default_to_postgres(self):
        """_reset_registry() resets the default provider name to 'postgres'."""
        register_checkpointer_provider("custom", default=True)(fake_neo4j_provider)
        assert get_active_provider_name() == "custom"
        _reset_registry()
        assert get_active_provider_name() == "postgres"


# ---------------------------------------------------------------------------
# Tests — Postgres provider registration via database module import
# ---------------------------------------------------------------------------


class TestPostgresProviderRegistration:
    """Tests that importing server.database registers the Postgres provider.

    These tests need the real Postgres provider registration to be active,
    so they re-register it explicitly after the autouse ``clean_registry``
    fixture has cleared the registry.
    """

    @staticmethod
    def _ensure_postgres_registered() -> None:
        """Re-register the Postgres provider after the autouse fixture reset."""
        import server.database

        # The module-level decorator ran at first import, but the autouse
        # fixture cleared the registry.  Re-register explicitly.
        register_checkpointer_provider("postgres", default=True)(
            server.database.checkpointer
        )

    def test_postgres_registered_on_import(self):
        """Importing server.database registers 'postgres' as a provider."""
        self._ensure_postgres_registered()
        assert "postgres" in get_registered_providers()

    def test_postgres_is_default_provider(self):
        """The Postgres provider is registered as the default."""
        self._ensure_postgres_registered()
        assert get_active_provider_name() == "postgres"

    @pytest.mark.asyncio
    async def test_postgres_provider_yields_none_without_database_url(self):
        """The Postgres provider yields None when DATABASE_URL is not configured."""
        import server.database as database_module

        self._ensure_postgres_registered()

        # Ensure database is not initialized
        database_module._database_url = None
        database_module._initialized = False

        try:
            async with create_checkpointer() as checkpointer_instance:
                assert checkpointer_instance is None
        finally:
            database_module._database_url = None
            database_module._initialized = False

    def test_resolve_returns_database_checkpointer_function(self):
        """resolve_checkpointer_provider() returns the database.checkpointer function."""
        import server.database

        self._ensure_postgres_registered()

        factory = resolve_checkpointer_provider()
        assert factory is server.database.checkpointer


# ---------------------------------------------------------------------------
# Tests — edge cases and defensive behavior
# ---------------------------------------------------------------------------


class TestEdgeCases:
    """Edge-case and defensive-behavior tests."""

    def test_register_provider_with_special_characters_in_name(self):
        """Provider names with special characters are accepted."""
        register_checkpointer_provider("my-custom_provider.v2")(fake_postgres_provider)
        assert "my-custom_provider.v2" in get_registered_providers()

    def test_case_sensitive_provider_names(self):
        """Provider names are case-sensitive."""
        register_checkpointer_provider("Postgres")(fake_postgres_provider)
        register_checkpointer_provider("postgres")(fake_neo4j_provider)
        assert len(get_registered_providers()) == 2

    def test_case_sensitive_env_var_matching(self, monkeypatch):
        """CHECKPOINTER_PROVIDER matching is case-sensitive."""
        register_checkpointer_provider("Postgres")(fake_postgres_provider)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "postgres")
        # "postgres" (lowercase) is not registered, only "Postgres"
        with pytest.raises(ValueError, match="Unknown checkpointer provider"):
            resolve_checkpointer_provider()

    @pytest.mark.asyncio
    async def test_provider_factory_exception_propagates(self):
        """Exceptions inside a provider factory propagate to the caller."""

        @register_checkpointer_provider("broken", default=True)
        @asynccontextmanager
        async def broken_provider() -> AsyncGenerator[Any, None]:
            raise ConnectionError("Neo4j unreachable")
            yield  # pragma: no cover

        with pytest.raises(ConnectionError, match="Neo4j unreachable"):
            async with create_checkpointer() as _:
                pass  # pragma: no cover
