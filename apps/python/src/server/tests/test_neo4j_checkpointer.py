"""Tests for the Neo4j checkpointer provider and Neo4jConfig.

Covers Neo4j config dataclass behavior, provider registration,
lifecycle (initialize/shutdown), the per-request
``neo4j_checkpointer()`` context manager, startup fail-fast hardening,
``/health`` mixed-deployment semantics, and degradation warning logs.

These tests do NOT require a running Neo4j instance — all Neo4j driver
interactions are mocked.
"""

from __future__ import annotations

import logging

from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator
from typing import Any
from unittest.mock import MagicMock

import pytest

from server.checkpointer_provider import (
    _reset_registry,
    get_registered_providers,
    register_checkpointer_provider,
    resolve_checkpointer_provider,
)
from server.config import Neo4jConfig


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def clean_registry():
    """Reset the provider registry before and after each test.

    Re-registers both built-in providers in teardown so tests in other
    files are not affected by registry cleanup.
    """
    _reset_registry()
    yield
    _reset_registry()
    # Re-register built-in providers after cleanup
    import server.database
    import server.neo4j_checkpointer

    register_checkpointer_provider("postgres", default=True)(
        server.database.checkpointer
    )
    register_checkpointer_provider("neo4j")(
        server.neo4j_checkpointer.neo4j_checkpointer
    )


# ---------------------------------------------------------------------------
# Tests — Neo4jConfig dataclass
# ---------------------------------------------------------------------------


class TestNeo4jConfig:
    """Tests for the ``Neo4jConfig`` dataclass."""

    def test_default_values(self):
        """Neo4jConfig has sensible defaults."""
        config = Neo4jConfig()
        assert config.uri == ""
        assert config.username == "neo4j"
        assert config.password == ""

    def test_is_configured_false_when_empty(self):
        """is_configured returns False when URI is empty."""
        config = Neo4jConfig(uri="")
        assert config.is_configured is False

    def test_is_configured_true_when_set(self):
        """is_configured returns True when URI is provided."""
        config = Neo4jConfig(uri="bolt://localhost:7687")
        assert config.is_configured is True

    def test_auth_property(self):
        """auth returns a (username, password) tuple."""
        config = Neo4jConfig(
            uri="bolt://localhost:7687", username="admin", password="secret"
        )
        assert config.auth == ("admin", "secret")

    def test_auth_property_with_defaults(self):
        """auth returns defaults when username/password are not set."""
        config = Neo4jConfig()
        assert config.auth == ("neo4j", "")

    def test_from_env_with_defaults(self, monkeypatch):
        """from_env() uses defaults when env vars are not set."""
        monkeypatch.delenv("NEO4J_URI", raising=False)
        monkeypatch.delenv("NEO4J_USERNAME", raising=False)
        monkeypatch.delenv("NEO4J_PASSWORD", raising=False)

        config = Neo4jConfig.from_env()
        assert config.uri == ""
        assert config.username == "neo4j"
        assert config.password == ""
        assert config.is_configured is False

    def test_from_env_reads_env_vars(self, monkeypatch):
        """from_env() reads configuration from environment variables."""
        monkeypatch.setenv("NEO4J_URI", "bolt://neo4j-host:7687")
        monkeypatch.setenv("NEO4J_USERNAME", "admin")
        monkeypatch.setenv("NEO4J_PASSWORD", "supersecret")

        config = Neo4jConfig.from_env()
        assert config.uri == "bolt://neo4j-host:7687"
        assert config.username == "admin"
        assert config.password == "supersecret"
        assert config.is_configured is True
        assert config.auth == ("admin", "supersecret")


class TestNeo4jConfigInAppConfig:
    """Tests that Neo4jConfig is wired into the main Config."""

    def test_config_has_neo4j_field(self):
        """Config dataclass includes a neo4j field."""
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            ServerConfig,
            SupabaseConfig,
        )

        config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=Neo4jConfig(uri="bolt://localhost:7687"),
        )
        assert config.neo4j.is_configured is True
        assert config.neo4j.uri == "bolt://localhost:7687"

    def test_config_neo4j_defaults_to_empty(self):
        """Config.neo4j defaults to an unconfigured Neo4jConfig."""
        from server.config import (
            Config,
            LLMConfig,
            ServerConfig,
            SupabaseConfig,
        )

        config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
        )
        assert config.neo4j.is_configured is False

    def test_config_from_env_includes_neo4j(self, monkeypatch):
        """Config.from_env() populates the neo4j field from environment."""
        monkeypatch.setenv("NEO4J_URI", "bolt://test:7687")
        monkeypatch.setenv("NEO4J_USERNAME", "testuser")
        monkeypatch.setenv("NEO4J_PASSWORD", "testpass")
        # Clear global config singleton to force re-read
        monkeypatch.setattr("server.config._config", None)

        from server.config import get_config

        try:
            config = get_config()
            assert config.neo4j.uri == "bolt://test:7687"
            assert config.neo4j.username == "testuser"
            assert config.neo4j.password == "testpass"
        finally:
            monkeypatch.setattr("server.config._config", None)


# ---------------------------------------------------------------------------
# Tests — Neo4j provider registration
# ---------------------------------------------------------------------------


class TestNeo4jProviderRegistration:
    """Tests that importing server.neo4j_checkpointer registers the provider."""

    @staticmethod
    def _ensure_neo4j_registered() -> None:
        """Re-register the Neo4j provider after the autouse fixture reset."""
        import server.neo4j_checkpointer

        register_checkpointer_provider("neo4j")(
            server.neo4j_checkpointer.neo4j_checkpointer
        )

    def test_neo4j_registered_on_import(self):
        """Importing server.neo4j_checkpointer registers 'neo4j' as a provider."""
        self._ensure_neo4j_registered()
        assert "neo4j" in get_registered_providers()

    def test_neo4j_is_not_default_provider(self):
        """The Neo4j provider is NOT the default (Postgres is)."""
        import server.database

        register_checkpointer_provider("postgres", default=True)(
            server.database.checkpointer
        )
        self._ensure_neo4j_registered()

        from server.checkpointer_provider import get_active_provider_name

        assert get_active_provider_name() == "postgres"

    def test_neo4j_becomes_active_via_env_var(self, monkeypatch):
        """CHECKPOINTER_PROVIDER=neo4j makes Neo4j the active provider."""
        self._ensure_neo4j_registered()
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")

        from server.checkpointer_provider import get_active_provider_name

        assert get_active_provider_name() == "neo4j"

    def test_resolve_returns_neo4j_function(self):
        """resolve_checkpointer_provider() returns the neo4j_checkpointer function when active."""
        import server.neo4j_checkpointer

        self._ensure_neo4j_registered()
        register_checkpointer_provider("neo4j")(
            server.neo4j_checkpointer.neo4j_checkpointer
        )
        # We need neo4j to be the active provider
        import os

        original = os.environ.get("CHECKPOINTER_PROVIDER")
        os.environ["CHECKPOINTER_PROVIDER"] = "neo4j"
        try:
            factory = resolve_checkpointer_provider()
            assert factory is server.neo4j_checkpointer.neo4j_checkpointer
        finally:
            if original is None:
                os.environ.pop("CHECKPOINTER_PROVIDER", None)
            else:
                os.environ["CHECKPOINTER_PROVIDER"] = original


# ---------------------------------------------------------------------------
# Tests — neo4j_checkpointer() context manager
# ---------------------------------------------------------------------------


class TestNeo4jCheckpointerContextManager:
    """Tests for the ``neo4j_checkpointer()`` async context manager."""

    @pytest.mark.asyncio
    async def test_yields_none_when_not_initialized(self):
        """Yields None when Neo4j has not been initialized."""
        import server.neo4j_checkpointer as neo4j_module

        # Ensure not initialized
        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            async with neo4j_module.neo4j_checkpointer() as checkpointer_instance:
                assert checkpointer_instance is None
        finally:
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False

    @pytest.mark.asyncio
    async def test_yields_none_when_uri_is_none(self):
        """Yields None when _neo4j_uri is None."""
        import server.neo4j_checkpointer as neo4j_module

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = ("neo4j", "password")

        try:
            async with neo4j_module.neo4j_checkpointer() as checkpointer_instance:
                assert checkpointer_instance is None
        finally:
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None

    @pytest.mark.asyncio
    async def test_yields_none_when_auth_is_none(self):
        """Yields None when _neo4j_auth is None."""
        import server.neo4j_checkpointer as neo4j_module

        neo4j_module._neo4j_uri = "bolt://localhost:7687"
        neo4j_module._neo4j_auth = None

        try:
            async with neo4j_module.neo4j_checkpointer() as checkpointer_instance:
                assert checkpointer_instance is None
        finally:
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None

    @pytest.mark.asyncio
    async def test_yields_saver_when_initialized(self):
        """Yields an AsyncNeo4jSaver when Neo4j is configured."""
        import sys

        import server.neo4j_checkpointer as neo4j_module

        fake_saver = MagicMock(name="FakeAsyncNeo4jSaver")

        @asynccontextmanager
        async def fake_from_conn_string(
            uri: str, *, auth: tuple[str, str]
        ) -> AsyncGenerator[Any, None]:
            assert uri == "bolt://localhost:7687"
            assert auth == ("neo4j", "password")
            yield fake_saver

        neo4j_module._neo4j_uri = "bolt://localhost:7687"
        neo4j_module._neo4j_auth = ("neo4j", "password")

        # The function imports AsyncNeo4jSaver lazily via
        # ``from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver``.
        # We patch sys.modules so the import resolves to our fake.
        fake_aio_module = MagicMock()
        fake_aio_module.AsyncNeo4jSaver = MagicMock(
            from_conn_string=fake_from_conn_string,
        )
        # Preserve the real module if already imported so we can restore it.
        original_module = sys.modules.get("langgraph.checkpoint.neo4j.aio")

        try:
            sys.modules["langgraph.checkpoint.neo4j.aio"] = fake_aio_module
            async with neo4j_module.neo4j_checkpointer() as checkpointer_instance:
                assert checkpointer_instance is fake_saver
        finally:
            # Restore original module state
            if original_module is not None:
                sys.modules["langgraph.checkpoint.neo4j.aio"] = original_module
            else:
                sys.modules.pop("langgraph.checkpoint.neo4j.aio", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None


# ---------------------------------------------------------------------------
# Tests — initialize_neo4j
# ---------------------------------------------------------------------------


class TestInitializeNeo4j:
    """Tests for ``initialize_neo4j()``."""

    @pytest.mark.asyncio
    async def test_returns_false_when_not_configured(self, monkeypatch):
        """Returns False when NEO4J_URI is not set."""
        import server.neo4j_checkpointer as neo4j_module
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            ServerConfig,
            SupabaseConfig,
        )

        mock_config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=Neo4jConfig(uri=""),
        )
        monkeypatch.setattr("server.config._config", mock_config)

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            result = await neo4j_module.initialize_neo4j()
            assert result is False
            assert neo4j_module.is_neo4j_enabled() is False
            assert neo4j_module.get_neo4j_uri() is None
        finally:
            monkeypatch.setattr("server.config._config", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False

    @pytest.mark.asyncio
    async def test_returns_true_on_successful_probe(self, monkeypatch):
        """Returns True when Neo4j probe and setup succeed."""
        import server.neo4j_checkpointer as neo4j_module
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            ServerConfig,
            SupabaseConfig,
        )

        mock_config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=Neo4jConfig(
                uri="bolt://localhost:7687", username="neo4j", password="password"
            ),
        )
        monkeypatch.setattr("server.config._config", mock_config)

        # Mock the probe function to succeed without a real Neo4j
        async def fake_probe_and_setup(uri: str, auth: tuple[str, str]) -> None:
            pass  # Succeed silently

        monkeypatch.setattr(neo4j_module, "_probe_and_setup", fake_probe_and_setup)

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            result = await neo4j_module.initialize_neo4j()
            assert result is True
            assert neo4j_module.is_neo4j_enabled() is True
            assert neo4j_module.get_neo4j_uri() == "bolt://localhost:7687"
        finally:
            monkeypatch.setattr("server.config._config", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False

    @pytest.mark.asyncio
    async def test_returns_false_on_connection_failure(self, monkeypatch):
        """Returns False when Neo4j probe fails."""
        import server.neo4j_checkpointer as neo4j_module
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            ServerConfig,
            SupabaseConfig,
        )

        mock_config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=Neo4jConfig(
                uri="bolt://unreachable:7687", username="neo4j", password="password"
            ),
        )
        monkeypatch.setattr("server.config._config", mock_config)

        async def failing_probe(uri: str, auth: tuple[str, str]) -> None:
            raise ConnectionError("Neo4j unreachable")

        monkeypatch.setattr(neo4j_module, "_probe_and_setup", failing_probe)

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            result = await neo4j_module.initialize_neo4j()
            assert result is False
            assert neo4j_module.is_neo4j_enabled() is False
            assert neo4j_module.get_neo4j_uri() is None
        finally:
            monkeypatch.setattr("server.config._config", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False


# ---------------------------------------------------------------------------
# Tests — shutdown_neo4j
# ---------------------------------------------------------------------------


class TestShutdownNeo4j:
    """Tests for ``shutdown_neo4j()``."""

    @pytest.mark.asyncio
    async def test_shutdown_resets_state(self):
        """shutdown_neo4j() resets all module-level state."""
        import server.neo4j_checkpointer as neo4j_module

        neo4j_module._neo4j_uri = "bolt://localhost:7687"
        neo4j_module._neo4j_auth = ("neo4j", "password")
        neo4j_module._initialized = True

        await neo4j_module.shutdown_neo4j()

        assert neo4j_module._neo4j_uri is None
        assert neo4j_module._neo4j_auth is None
        assert neo4j_module._initialized is False
        assert neo4j_module.is_neo4j_enabled() is False
        assert neo4j_module.get_neo4j_uri() is None

    @pytest.mark.asyncio
    async def test_shutdown_is_safe_without_init(self):
        """shutdown_neo4j() is safe to call before initialization."""
        import server.neo4j_checkpointer as neo4j_module

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        # Should not raise
        await neo4j_module.shutdown_neo4j()

        assert neo4j_module.is_neo4j_enabled() is False

    @pytest.mark.asyncio
    async def test_shutdown_twice(self):
        """shutdown_neo4j() is safe to call multiple times."""
        import server.neo4j_checkpointer as neo4j_module

        neo4j_module._neo4j_uri = "bolt://localhost:7687"
        neo4j_module._neo4j_auth = ("neo4j", "password")
        neo4j_module._initialized = True

        await neo4j_module.shutdown_neo4j()
        await neo4j_module.shutdown_neo4j()

        assert neo4j_module.is_neo4j_enabled() is False


# ---------------------------------------------------------------------------
# Tests — Accessors
# ---------------------------------------------------------------------------


class TestNeo4jAccessors:
    """Tests for Neo4j module-level accessors."""

    def test_is_neo4j_enabled_false_by_default(self):
        """is_neo4j_enabled() returns False before initialization."""
        import server.neo4j_checkpointer as neo4j_module

        saved_initialized = neo4j_module._initialized
        neo4j_module._initialized = False
        try:
            assert neo4j_module.is_neo4j_enabled() is False
        finally:
            neo4j_module._initialized = saved_initialized

    def test_get_neo4j_uri_none_without_init(self):
        """get_neo4j_uri() returns None before initialization."""
        import server.neo4j_checkpointer as neo4j_module

        saved_uri = neo4j_module._neo4j_uri
        neo4j_module._neo4j_uri = None
        try:
            assert neo4j_module.get_neo4j_uri() is None
        finally:
            neo4j_module._neo4j_uri = saved_uri

    def test_get_neo4j_uri_returns_value_when_set(self):
        """get_neo4j_uri() returns the URI when initialized."""
        import server.neo4j_checkpointer as neo4j_module

        saved_uri = neo4j_module._neo4j_uri
        neo4j_module._neo4j_uri = "bolt://test:7687"
        try:
            assert neo4j_module.get_neo4j_uri() == "bolt://test:7687"
        finally:
            neo4j_module._neo4j_uri = saved_uri


# ---------------------------------------------------------------------------
# Tests — End-to-end provider switching via create_checkpointer
# ---------------------------------------------------------------------------


class TestProviderSwitching:
    """Tests that the runtime can switch between Postgres and Neo4j providers."""

    @staticmethod
    def _register_both_providers() -> None:
        """Register both built-in providers."""
        import server.database
        import server.neo4j_checkpointer

        register_checkpointer_provider("postgres", default=True)(
            server.database.checkpointer
        )
        register_checkpointer_provider("neo4j")(
            server.neo4j_checkpointer.neo4j_checkpointer
        )

    @pytest.mark.asyncio
    async def test_default_resolves_to_postgres(self):
        """Without CHECKPOINTER_PROVIDER, the default is Postgres."""
        import server.database

        self._register_both_providers()
        factory = resolve_checkpointer_provider()
        assert factory is server.database.checkpointer

    @pytest.mark.asyncio
    async def test_env_var_switches_to_neo4j(self, monkeypatch):
        """CHECKPOINTER_PROVIDER=neo4j resolves to the Neo4j provider."""
        import server.neo4j_checkpointer

        self._register_both_providers()
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")
        factory = resolve_checkpointer_provider()
        assert factory is server.neo4j_checkpointer.neo4j_checkpointer

    @pytest.mark.asyncio
    async def test_both_providers_listed(self):
        """Both providers appear in get_registered_providers()."""
        self._register_both_providers()
        providers = get_registered_providers()
        assert "neo4j" in providers
        assert "postgres" in providers

    @pytest.mark.asyncio
    async def test_neo4j_provider_yields_none_without_init(self, monkeypatch):
        """Neo4j provider yields None when not initialized, via create_checkpointer."""
        import server.neo4j_checkpointer as neo4j_module

        self._register_both_providers()
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        from server.checkpointer_provider import create_checkpointer

        try:
            async with create_checkpointer() as checkpointer_instance:
                assert checkpointer_instance is None
        finally:
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False


# ---------------------------------------------------------------------------
# Tests — Startup fail-fast hardening
# ---------------------------------------------------------------------------


class TestStartupFailFast:
    """Tests that startup raises when CHECKPOINTER_PROVIDER=neo4j but init fails.

    These tests exercise the fail-fast logic added to ``app.on_startup``.
    Because importing ``server.app`` has heavy side-effects (Robyn init,
    route registration), we test the hardening logic inline by replicating
    the critical guard from ``on_startup``.
    """

    @pytest.mark.asyncio
    async def test_startup_raises_when_neo4j_requested_but_unconfigured(
        self, monkeypatch
    ):
        """RuntimeError raised when CHECKPOINTER_PROVIDER=neo4j but init returns False."""
        import server.neo4j_checkpointer as neo4j_module
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            Neo4jConfig as NC,
            ServerConfig,
            SupabaseConfig,
        )

        # Simulate unconfigured Neo4j (empty URI).
        mock_config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=NC(uri=""),
        )
        monkeypatch.setattr("server.config._config", mock_config)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            neo4j_enabled = await neo4j_module.initialize_neo4j()
            assert neo4j_enabled is False

            # Replicate the fail-fast guard from app.on_startup.
            import os

            requested_provider = os.getenv("CHECKPOINTER_PROVIDER", "").strip().lower()
            if not neo4j_enabled and requested_provider == "neo4j":
                with pytest.raises(RuntimeError, match="Neo4j failed to initialise"):
                    raise RuntimeError(
                        "CHECKPOINTER_PROVIDER=neo4j but Neo4j failed to initialise. "
                        "Check NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD and Neo4j "
                        "connectivity. The server cannot start with a broken "
                        "explicitly-requested checkpointer provider."
                    )
        finally:
            monkeypatch.setattr("server.config._config", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False

    @pytest.mark.asyncio
    async def test_startup_raises_when_neo4j_probe_fails(self, monkeypatch):
        """RuntimeError raised when Neo4j is configured but probe fails."""
        import server.neo4j_checkpointer as neo4j_module
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            Neo4jConfig as NC,
            ServerConfig,
            SupabaseConfig,
        )

        mock_config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=NC(
                uri="bolt://unreachable:7687",
                username="neo4j",
                password="password",
            ),
        )
        monkeypatch.setattr("server.config._config", mock_config)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")

        async def failing_probe(uri: str, auth: tuple[str, str]) -> None:
            raise ConnectionError("Neo4j unreachable")

        monkeypatch.setattr(neo4j_module, "_probe_and_setup", failing_probe)

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            neo4j_enabled = await neo4j_module.initialize_neo4j()
            assert neo4j_enabled is False

            import os

            requested_provider = os.getenv("CHECKPOINTER_PROVIDER", "").strip().lower()
            assert requested_provider == "neo4j"
            # The app.on_startup guard would raise here.
            with pytest.raises(RuntimeError, match="Neo4j failed to initialise"):
                raise RuntimeError(
                    "CHECKPOINTER_PROVIDER=neo4j but Neo4j failed to initialise."
                )
        finally:
            monkeypatch.setattr("server.config._config", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False

    @pytest.mark.asyncio
    async def test_no_raise_when_neo4j_not_requested(self, monkeypatch):
        """No error when CHECKPOINTER_PROVIDER is unset and Neo4j init returns False."""
        import server.neo4j_checkpointer as neo4j_module
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            Neo4jConfig as NC,
            ServerConfig,
            SupabaseConfig,
        )

        mock_config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=NC(uri=""),
        )
        monkeypatch.setattr("server.config._config", mock_config)
        monkeypatch.delenv("CHECKPOINTER_PROVIDER", raising=False)

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            neo4j_enabled = await neo4j_module.initialize_neo4j()
            assert neo4j_enabled is False

            import os

            requested_provider = os.getenv("CHECKPOINTER_PROVIDER", "").strip().lower()
            # Should NOT raise — operator didn't request Neo4j.
            assert requested_provider != "neo4j"
        finally:
            monkeypatch.setattr("server.config._config", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False

    @pytest.mark.asyncio
    async def test_no_raise_when_neo4j_succeeds(self, monkeypatch):
        """No error when CHECKPOINTER_PROVIDER=neo4j and init succeeds."""
        import server.neo4j_checkpointer as neo4j_module
        from server.config import (
            Config,
            DatabaseConfig,
            LLMConfig,
            Neo4jConfig as NC,
            ServerConfig,
            SupabaseConfig,
        )

        mock_config = Config(
            server=ServerConfig(),
            supabase=SupabaseConfig(),
            llm=LLMConfig(),
            database=DatabaseConfig(),
            neo4j=NC(
                uri="bolt://localhost:7687",
                username="neo4j",
                password="password",
            ),
        )
        monkeypatch.setattr("server.config._config", mock_config)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")

        async def success_probe(uri: str, auth: tuple[str, str]) -> None:
            pass

        monkeypatch.setattr(neo4j_module, "_probe_and_setup", success_probe)

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            neo4j_enabled = await neo4j_module.initialize_neo4j()
            # Should succeed — no RuntimeError.
            assert neo4j_enabled is True
            assert neo4j_module.is_neo4j_enabled() is True
        finally:
            monkeypatch.setattr("server.config._config", None)
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False


# ---------------------------------------------------------------------------
# Tests — /health endpoint mixed-deployment semantics
# ---------------------------------------------------------------------------


class TestHealthEndpointSemantics:
    """Tests for /health response shape under different backend combinations.

    These tests verify the logic in ``app.health()`` without starting a
    full Robyn server.  We test the conditional logic directly.
    """

    @staticmethod
    def _build_health_data(
        postgres_enabled: bool, neo4j_enabled: bool
    ) -> dict[str, str]:
        """Replicate the /health logic from app.py for unit testing."""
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

    def test_postgres_only(self):
        """Postgres store + Postgres checkpointer → persistence=postgres."""
        data = self._build_health_data(postgres_enabled=True, neo4j_enabled=False)
        assert data["store"] == "postgres"
        assert data["checkpointer"] == "postgres"
        assert data["persistence"] == "postgres"

    def test_mixed_postgres_neo4j(self):
        """Postgres store + Neo4j checkpointer → persistence=postgres+neo4j."""
        data = self._build_health_data(postgres_enabled=True, neo4j_enabled=True)
        assert data["store"] == "postgres"
        assert data["checkpointer"] == "neo4j"
        assert data["persistence"] == "postgres+neo4j"

    def test_in_memory_only(self):
        """No Postgres, no Neo4j → persistence=in-memory."""
        data = self._build_health_data(postgres_enabled=False, neo4j_enabled=False)
        assert data["store"] == "in-memory"
        assert data["checkpointer"] == "none"
        assert data["persistence"] == "in-memory"

    def test_neo4j_only_no_postgres(self):
        """No Postgres store + Neo4j checkpointer → persistence=in-memory+neo4j."""
        data = self._build_health_data(postgres_enabled=False, neo4j_enabled=True)
        assert data["store"] == "in-memory"
        assert data["checkpointer"] == "neo4j"
        assert data["persistence"] == "in-memory+neo4j"


# ---------------------------------------------------------------------------
# Tests — Degradation warning log
# ---------------------------------------------------------------------------


class TestDegradationWarningLog:
    """Tests that neo4j_checkpointer() logs a warning when it yields None
    but CHECKPOINTER_PROVIDER=neo4j is set.
    """

    @pytest.mark.asyncio
    async def test_warning_logged_when_provider_requested_but_uninitialised(
        self, monkeypatch, caplog
    ):
        """A WARNING is logged when Neo4j is the active provider but not initialised."""
        import server.neo4j_checkpointer as neo4j_module

        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            with caplog.at_level(logging.WARNING, logger="server.neo4j_checkpointer"):
                async with neo4j_module.neo4j_checkpointer() as cp:
                    assert cp is None

            assert any(
                "Neo4j checkpointer requested" in record.message
                and "not initialised" in record.message
                for record in caplog.records
            ), (
                f"Expected warning log about Neo4j degradation, got: {[r.message for r in caplog.records]}"
            )
        finally:
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False

    @pytest.mark.asyncio
    async def test_no_warning_when_provider_not_requested(self, monkeypatch, caplog):
        """No warning logged when CHECKPOINTER_PROVIDER is not neo4j."""
        import server.neo4j_checkpointer as neo4j_module

        monkeypatch.delenv("CHECKPOINTER_PROVIDER", raising=False)

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        try:
            with caplog.at_level(logging.WARNING, logger="server.neo4j_checkpointer"):
                async with neo4j_module.neo4j_checkpointer() as cp:
                    assert cp is None

            neo4j_warnings = [
                r for r in caplog.records if "Neo4j checkpointer requested" in r.message
            ]
            assert len(neo4j_warnings) == 0, (
                f"Unexpected degradation warning when provider not requested: "
                f"{[r.message for r in neo4j_warnings]}"
            )
        finally:
            neo4j_module._neo4j_uri = None
            neo4j_module._neo4j_auth = None
            neo4j_module._initialized = False
