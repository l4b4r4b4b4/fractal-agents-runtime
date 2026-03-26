"""Integration tests for the Neo4j checkpointer against a real Neo4j instance.

These tests require a running Neo4j instance. They are skipped automatically
when Neo4j is not reachable.

Default connection (override via environment variables):
    NEO4J_URI=bolt://localhost:7688
    NEO4J_USERNAME=neo4j
    NEO4J_PASSWORD=password

Run explicitly::

    cd apps/python && NEO4J_URI=bolt://localhost:7688 NEO4J_PASSWORD=password \
        uv run pytest src/server/tests/test_neo4j_integration.py -v
"""

from __future__ import annotations

import os
import uuid
import logging

import pytest

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Connection parameters — read from env or use docker-compose defaults
# ---------------------------------------------------------------------------

NEO4J_URI = os.getenv("NEO4J_URI", "bolt://localhost:7688")
NEO4J_USERNAME = os.getenv("NEO4J_USERNAME", "neo4j")
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "password")
NEO4J_AUTH = (NEO4J_USERNAME, NEO4J_PASSWORD)

# ---------------------------------------------------------------------------
# Skip guard — probe Neo4j before collecting tests
# ---------------------------------------------------------------------------


def _neo4j_is_reachable() -> bool:
    """Return True if we can open a bolt connection to Neo4j."""
    try:
        import neo4j

        driver = neo4j.GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        driver.verify_connectivity()
        driver.close()
        return True
    except Exception as exc:
        logger.warning("Neo4j not reachable at %s: %s", NEO4J_URI, exc)
        return False


_neo4j_available = _neo4j_is_reachable()

pytestmark = pytest.mark.skipif(
    not _neo4j_available,
    reason=f"Neo4j not reachable at {NEO4J_URI}",
)


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _set_neo4j_env(monkeypatch):
    """Ensure Neo4j env vars are set for the duration of each test."""
    monkeypatch.setenv("NEO4J_URI", NEO4J_URI)
    monkeypatch.setenv("NEO4J_USERNAME", NEO4J_USERNAME)
    monkeypatch.setenv("NEO4J_PASSWORD", NEO4J_PASSWORD)


@pytest.fixture()
def thread_id() -> str:
    """Generate a unique thread ID for test isolation."""
    return str(uuid.uuid4())


@pytest.fixture()
def checkpoint_ns() -> str:
    """Generate a unique checkpoint namespace for test isolation."""
    return f"test-ns-{uuid.uuid4().hex[:8]}"


# ---------------------------------------------------------------------------
# 1. Raw driver connectivity
# ---------------------------------------------------------------------------


class TestNeo4jConnectivity:
    """Verify raw Neo4j driver connectivity and basic Cypher execution."""

    def test_driver_connects(self):
        """The neo4j Python driver can connect and verify connectivity."""
        import neo4j

        driver = neo4j.GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        try:
            driver.verify_connectivity()
        finally:
            driver.close()

    def test_cypher_query(self):
        """A simple Cypher query returns the expected result."""
        import neo4j

        driver = neo4j.GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        try:
            with driver.session() as session:
                result = session.run("RETURN 1 AS n")
                record = result.single()
                assert record is not None
                assert record["n"] == 1
        finally:
            driver.close()

    def test_server_version(self):
        """The server reports a version string (sanity check)."""
        import neo4j

        driver = neo4j.GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        try:
            info = driver.get_server_info()
            version = info.agent
            logger.info("Neo4j server agent: %s", version)
            assert version  # non-empty
        finally:
            driver.close()


# ---------------------------------------------------------------------------
# 2. AsyncNeo4jSaver — from_conn_string lifecycle
# ---------------------------------------------------------------------------


class TestAsyncNeo4jSaverLifecycle:
    """Verify that AsyncNeo4jSaver opens and closes cleanly."""

    @pytest.mark.asyncio
    async def test_from_conn_string_context_manager(self):
        """from_conn_string yields a usable saver and cleans up."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver

        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver:
            assert saver is not None
            # The saver should have the standard BaseCheckpointSaver interface.
            assert hasattr(saver, "aget")
            assert hasattr(saver, "aput")
            assert hasattr(saver, "alist")
            assert hasattr(saver, "setup")

    @pytest.mark.asyncio
    async def test_setup_is_idempotent(self):
        """Calling setup() multiple times does not raise."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver

        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver:
            # First call — creates schema.
            await saver.setup()
            # Second call — should be a no-op.
            await saver.setup()
            # Third call — still fine.
            await saver.setup()

    @pytest.mark.asyncio
    async def test_multiple_sequential_savers(self):
        """Multiple sequential savers can be created without conflict."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver

        for _ in range(3):
            async with AsyncNeo4jSaver.from_conn_string(
                NEO4J_URI, auth=NEO4J_AUTH
            ) as saver:
                await saver.setup()


# ---------------------------------------------------------------------------
# 3. Schema setup verification
# ---------------------------------------------------------------------------


class TestSchemaSetup:
    """Verify that setup() creates the expected Neo4j schema objects."""

    @pytest.mark.asyncio
    async def test_checkpoint_nodes_exist_after_setup(self):
        """After setup(), the required node labels are queryable."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver
        import neo4j as neo4j_driver

        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver:
            await saver.setup()

        # Use the sync driver to inspect schema.
        driver = neo4j_driver.GraphDatabase.driver(NEO4J_URI, auth=NEO4J_AUTH)
        try:
            with driver.session() as session:
                # The checkpointer creates CheckpointMigration nodes to track
                # schema versions. At least one should exist after setup().
                result = session.run(
                    "MATCH (m:CheckpointMigration) RETURN count(m) AS cnt"
                )
                record = result.single()
                assert record is not None
                assert record["cnt"] >= 1, (
                    "Expected at least one CheckpointMigration node after setup()"
                )
        finally:
            driver.close()


# ---------------------------------------------------------------------------
# 4. Checkpoint CRUD — write, read, list
# ---------------------------------------------------------------------------


class TestCheckpointCRUD:
    """Test writing, reading, and listing checkpoints via the async saver."""

    @pytest.mark.asyncio
    async def test_put_and_get_checkpoint(self, thread_id):
        """A checkpoint written with aput can be read back with aget_tuple."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver
        from langgraph.checkpoint.base import (
            CheckpointMetadata,
            create_checkpoint,
            empty_checkpoint,
        )

        config = {"configurable": {"thread_id": thread_id}}

        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver:
            await saver.setup()

            # Create a checkpoint.
            checkpoint = create_checkpoint(empty_checkpoint(), None, 1)
            metadata = CheckpointMetadata(
                source="input",
                step=1,
                writes={"messages": [{"role": "user", "content": "hello"}]},
                parents={},
            )

            saved_config = await saver.aput(config, checkpoint, metadata, {})
            assert saved_config is not None

            # Read it back.
            got = await saver.aget_tuple(config)
            assert got is not None, "aget_tuple returned None after aput"
            assert got.checkpoint["id"] == checkpoint["id"]

    @pytest.mark.asyncio
    async def test_list_checkpoints(self, thread_id):
        """Multiple checkpoints for the same thread are listable."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver
        from langgraph.checkpoint.base import (
            CheckpointMetadata,
            create_checkpoint,
            empty_checkpoint,
        )

        config = {"configurable": {"thread_id": thread_id}}

        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver:
            await saver.setup()

            # Write 3 checkpoints.
            prev = empty_checkpoint()
            for step in range(1, 4):
                cp = create_checkpoint(prev, None, step)
                metadata = CheckpointMetadata(
                    source="input",
                    step=step,
                    writes={"step": step},
                    parents={},
                )
                await saver.aput(config, cp, metadata, {})
                prev = cp

            # List them.
            listed = [item async for item in saver.alist(config)]
            assert len(listed) >= 3, (
                f"Expected at least 3 checkpoints, got {len(listed)}"
            )

    @pytest.mark.asyncio
    async def test_get_returns_none_for_unknown_thread(self):
        """aget_tuple returns None for a thread that has no checkpoints."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver

        config = {"configurable": {"thread_id": f"nonexistent-{uuid.uuid4()}"}}

        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver:
            await saver.setup()
            result = await saver.aget_tuple(config)
            assert result is None


# ---------------------------------------------------------------------------
# 5. Thread persistence across saver instances
# ---------------------------------------------------------------------------


class TestThreadPersistence:
    """Verify that checkpoint state persists across separate saver instances.

    This simulates a server restart — each saver instance is a fresh
    connection, like a new per-request context manager.
    """

    @pytest.mark.asyncio
    async def test_state_survives_saver_reconnect(self, thread_id):
        """A checkpoint written by one saver is readable by a new saver."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver
        from langgraph.checkpoint.base import (
            CheckpointMetadata,
            create_checkpoint,
            empty_checkpoint,
        )

        config = {"configurable": {"thread_id": thread_id}}

        # Write with saver instance #1.
        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver1:
            await saver1.setup()
            checkpoint = create_checkpoint(empty_checkpoint(), None, 1)
            metadata = CheckpointMetadata(
                source="input",
                step=1,
                writes={"messages": [{"role": "user", "content": "persist me"}]},
                parents={},
            )
            await saver1.aput(config, checkpoint, metadata, {})

        # Read with saver instance #2 (fresh connection).
        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver2:
            got = await saver2.aget_tuple(config)
            assert got is not None, (
                "Checkpoint not found after reconnect — state did not persist"
            )
            assert got.checkpoint["id"] == checkpoint["id"]

    @pytest.mark.asyncio
    async def test_multiple_threads_isolated(self):
        """Checkpoints for different threads do not interfere."""
        from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver
        from langgraph.checkpoint.base import (
            CheckpointMetadata,
            create_checkpoint,
            empty_checkpoint,
        )

        thread_a = str(uuid.uuid4())
        thread_b = str(uuid.uuid4())

        async with AsyncNeo4jSaver.from_conn_string(
            NEO4J_URI, auth=NEO4J_AUTH
        ) as saver:
            await saver.setup()

            # Write to thread A.
            cp_a = create_checkpoint(empty_checkpoint(), None, 1)
            await saver.aput(
                {"configurable": {"thread_id": thread_a}},
                cp_a,
                CheckpointMetadata(
                    source="input", step=1, writes={"thread": "A"}, parents={}
                ),
                {},
            )

            # Write to thread B.
            cp_b = create_checkpoint(empty_checkpoint(), None, 1)
            await saver.aput(
                {"configurable": {"thread_id": thread_b}},
                cp_b,
                CheckpointMetadata(
                    source="input", step=1, writes={"thread": "B"}, parents={}
                ),
                {},
            )

            # Read thread A — should get A's checkpoint.
            got_a = await saver.aget_tuple({"configurable": {"thread_id": thread_a}})
            assert got_a is not None
            assert got_a.checkpoint["id"] == cp_a["id"]

            # Read thread B — should get B's checkpoint.
            got_b = await saver.aget_tuple({"configurable": {"thread_id": thread_b}})
            assert got_b is not None
            assert got_b.checkpoint["id"] == cp_b["id"]

            # Thread C (never written) — should be None.
            got_c = await saver.aget_tuple(
                {"configurable": {"thread_id": str(uuid.uuid4())}}
            )
            assert got_c is None


# ---------------------------------------------------------------------------
# 6. Provider abstraction — initialize_neo4j / neo4j_checkpointer
# ---------------------------------------------------------------------------


class TestProviderAbstraction:
    """Test the runtime provider layer against a live Neo4j instance."""

    @pytest.mark.asyncio
    async def test_initialize_neo4j_succeeds(self, monkeypatch):
        """initialize_neo4j() returns True against a live Neo4j."""
        import server.neo4j_checkpointer as neo4j_module

        # Reset module state.
        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        # Force config reload.
        monkeypatch.setattr("server.config._config", None)

        try:
            result = await neo4j_module.initialize_neo4j()
            assert result is True, "initialize_neo4j() should return True"
            assert neo4j_module.is_neo4j_enabled() is True
            assert neo4j_module.get_neo4j_uri() == NEO4J_URI
        finally:
            await neo4j_module.shutdown_neo4j()
            monkeypatch.setattr("server.config._config", None)

    @pytest.mark.asyncio
    async def test_neo4j_checkpointer_yields_saver(self, monkeypatch):
        """neo4j_checkpointer() yields a real AsyncNeo4jSaver after init."""
        import server.neo4j_checkpointer as neo4j_module

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        monkeypatch.setattr("server.config._config", None)

        try:
            ok = await neo4j_module.initialize_neo4j()
            assert ok is True

            async with neo4j_module.neo4j_checkpointer() as cp:
                assert cp is not None
                # Should be an AsyncNeo4jSaver with the standard interface.
                assert hasattr(cp, "aget_tuple")
                assert hasattr(cp, "aput")
                assert hasattr(cp, "alist")
        finally:
            await neo4j_module.shutdown_neo4j()
            monkeypatch.setattr("server.config._config", None)

    @pytest.mark.asyncio
    async def test_create_checkpointer_with_neo4j_provider(self, monkeypatch):
        """create_checkpointer() resolves to Neo4j when CHECKPOINTER_PROVIDER=neo4j."""
        import server.neo4j_checkpointer as neo4j_module
        from server.checkpointer_provider import (
            _reset_registry,
            create_checkpointer,
            register_checkpointer_provider,
        )

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False

        monkeypatch.setattr("server.config._config", None)
        monkeypatch.setenv("CHECKPOINTER_PROVIDER", "neo4j")

        try:
            ok = await neo4j_module.initialize_neo4j()
            assert ok is True

            # Re-register providers (autouse fixture in other tests may
            # have cleared the registry).
            _reset_registry()
            import server.database

            register_checkpointer_provider("postgres", default=True)(
                server.database.checkpointer
            )
            register_checkpointer_provider("neo4j")(neo4j_module.neo4j_checkpointer)

            async with create_checkpointer() as cp:
                assert cp is not None
                assert hasattr(cp, "aget_tuple")
        finally:
            await neo4j_module.shutdown_neo4j()
            monkeypatch.setattr("server.config._config", None)
            # Restore registry for other tests.
            _reset_registry()
            import server.database

            register_checkpointer_provider("postgres", default=True)(
                server.database.checkpointer
            )
            register_checkpointer_provider("neo4j")(neo4j_module.neo4j_checkpointer)

    @pytest.mark.asyncio
    async def test_shutdown_and_reinitialize(self, monkeypatch):
        """Neo4j can be shut down and reinitialised cleanly."""
        import server.neo4j_checkpointer as neo4j_module

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False
        monkeypatch.setattr("server.config._config", None)

        try:
            # First init.
            assert await neo4j_module.initialize_neo4j() is True
            assert neo4j_module.is_neo4j_enabled() is True

            # Shutdown.
            await neo4j_module.shutdown_neo4j()
            assert neo4j_module.is_neo4j_enabled() is False

            # Re-init.
            assert await neo4j_module.initialize_neo4j() is True
            assert neo4j_module.is_neo4j_enabled() is True

            # Verify it still works.
            async with neo4j_module.neo4j_checkpointer() as cp:
                assert cp is not None
        finally:
            await neo4j_module.shutdown_neo4j()
            monkeypatch.setattr("server.config._config", None)


# ---------------------------------------------------------------------------
# 7. End-to-end: write via provider, read via provider
# ---------------------------------------------------------------------------


class TestEndToEndProviderRoundtrip:
    """Write and read checkpoints through the provider abstraction layer
    against the live Neo4j instance.
    """

    @pytest.mark.asyncio
    async def test_roundtrip_through_provider(self, monkeypatch, thread_id):
        """A checkpoint written via neo4j_checkpointer() persists and is
        readable by a second neo4j_checkpointer() call."""
        import server.neo4j_checkpointer as neo4j_module
        from langgraph.checkpoint.base import (
            CheckpointMetadata,
            create_checkpoint,
            empty_checkpoint,
        )

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False
        monkeypatch.setattr("server.config._config", None)

        config = {"configurable": {"thread_id": thread_id}}

        try:
            ok = await neo4j_module.initialize_neo4j()
            assert ok is True

            # Write.
            async with neo4j_module.neo4j_checkpointer() as saver:
                assert saver is not None
                await saver.setup()

                checkpoint = create_checkpoint(empty_checkpoint(), None, 1)
                metadata = CheckpointMetadata(
                    source="input",
                    step=1,
                    writes={
                        "messages": [
                            {"role": "user", "content": "e2e provider test"},
                        ]
                    },
                    parents={},
                )
                await saver.aput(config, checkpoint, metadata, {})

            # Read (fresh saver via provider).
            async with neo4j_module.neo4j_checkpointer() as saver2:
                got = await saver2.aget_tuple(config)
                assert got is not None, "Roundtrip failed — checkpoint not found"
                assert got.checkpoint["id"] == checkpoint["id"]
                assert got.metadata["step"] == 1
                assert got.metadata["source"] == "input"

        finally:
            await neo4j_module.shutdown_neo4j()
            monkeypatch.setattr("server.config._config", None)

    @pytest.mark.asyncio
    async def test_multi_step_conversation(self, monkeypatch, thread_id):
        """Simulate a multi-turn conversation with sequential checkpoints."""
        import server.neo4j_checkpointer as neo4j_module
        from langgraph.checkpoint.base import (
            CheckpointMetadata,
            create_checkpoint,
            empty_checkpoint,
        )

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False
        monkeypatch.setattr("server.config._config", None)

        config = {"configurable": {"thread_id": thread_id}}

        try:
            ok = await neo4j_module.initialize_neo4j()
            assert ok is True

            prev = empty_checkpoint()
            checkpoint_ids: list[str] = []

            # Simulate 5 conversation turns, each with its own saver.
            for step in range(1, 6):
                async with neo4j_module.neo4j_checkpointer() as saver:
                    await saver.setup()
                    cp = create_checkpoint(prev, None, step)
                    metadata = CheckpointMetadata(
                        source="input",
                        step=step,
                        writes={
                            "messages": [
                                {"role": "user", "content": f"turn {step}"},
                            ]
                        },
                        parents={},
                    )
                    await saver.aput(config, cp, metadata, {})
                    checkpoint_ids.append(cp["id"])
                    prev = cp

            # Verify the latest checkpoint is the last one written.
            async with neo4j_module.neo4j_checkpointer() as saver:
                got = await saver.aget_tuple(config)
                assert got is not None
                assert got.checkpoint["id"] == checkpoint_ids[-1]
                assert got.metadata["step"] == 5

                # Verify history has all 5 checkpoints.
                history = [item async for item in saver.alist(config)]
                assert len(history) >= 5, (
                    f"Expected at least 5 checkpoints in history, got {len(history)}"
                )

        finally:
            await neo4j_module.shutdown_neo4j()
            monkeypatch.setattr("server.config._config", None)


# ---------------------------------------------------------------------------
# 8. Concurrent saver instances (simulate parallel requests)
# ---------------------------------------------------------------------------


class TestConcurrentSavers:
    """Verify that multiple concurrent saver instances don't conflict."""

    @pytest.mark.asyncio
    async def test_parallel_writes_to_different_threads(self, monkeypatch):
        """Multiple savers writing to different threads simultaneously."""
        import asyncio
        import server.neo4j_checkpointer as neo4j_module
        from langgraph.checkpoint.base import (
            CheckpointMetadata,
            create_checkpoint,
            empty_checkpoint,
        )

        neo4j_module._neo4j_uri = None
        neo4j_module._neo4j_auth = None
        neo4j_module._initialized = False
        monkeypatch.setattr("server.config._config", None)

        try:
            ok = await neo4j_module.initialize_neo4j()
            assert ok is True

            thread_ids = [str(uuid.uuid4()) for _ in range(5)]
            results: dict[str, str] = {}

            async def write_checkpoint(tid: str) -> None:
                async with neo4j_module.neo4j_checkpointer() as saver:
                    await saver.setup()
                    cp = create_checkpoint(empty_checkpoint(), None, 1)
                    metadata = CheckpointMetadata(
                        source="input",
                        step=1,
                        writes={"thread": tid},
                        parents={},
                    )
                    await saver.aput(
                        {"configurable": {"thread_id": tid}},
                        cp,
                        metadata,
                        {},
                    )
                    results[tid] = cp["id"]

            # Run all writes concurrently.
            await asyncio.gather(*[write_checkpoint(tid) for tid in thread_ids])

            assert len(results) == 5, "Not all concurrent writes completed"

            # Verify each thread's checkpoint is independently readable.
            async with neo4j_module.neo4j_checkpointer() as saver:
                for tid in thread_ids:
                    got = await saver.aget_tuple({"configurable": {"thread_id": tid}})
                    assert got is not None, (
                        f"Checkpoint for thread {tid} not found after concurrent write"
                    )
                    assert got.checkpoint["id"] == results[tid]

        finally:
            await neo4j_module.shutdown_neo4j()
            monkeypatch.setattr("server.config._config", None)
