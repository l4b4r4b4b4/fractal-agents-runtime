# Task-01: Postgres-First Checkpointer Decorator Extraction

## Status
- [ ] Not Started
- [ ] In Progress
- [ ] Blocked
- [x] Complete

## Objective
Extract the current LangGraph checkpointer wiring behind a small, explicit abstraction that is safe to ship in the next release, starting with the existing Postgres implementation only. The immediate goal is to stop hard-coding direct Postgres checkpointer construction at runtime and introduce a decorator/provider seam that can later switch to the new `langgraph-checkpoint-neo4j` (v0.0.0) `AsyncNeo4jSaver` without changing graph call sites.

---

## Context
The current Python runtime already injects a per-request LangGraph checkpointer into graph compilation. That behavior lives in the runtime/database path and is tightly coupled to the current `AsyncPostgresSaver.from_conn_string(...)` implementation.

This task exists to create the first safe extraction step:

1. Preserve the current Postgres behavior exactly.
2. Factor the runtime-facing checkpointer creation behind a provider/decorator layer.
3. Keep graph factories unaware of backend selection details.
4. Create a narrow extension point for `langgraph-checkpoint-neo4j` `AsyncNeo4jSaver` as a second provider.

This is deliberately a **Postgres-first** task because the release window is short and the existing implementation is already working. Shipping the abstraction first is lower risk than attempting a full dual-backend rollout immediately.

### Neo4j Package Research Impact on This Task

The `langgraph-checkpoint-neo4j` v0.0.0 package has been confirmed on PyPI (2026-03-26). Source analysis reveals the following critical facts that inform how we design the abstraction:

1. **Identical lifecycle pattern** — `AsyncNeo4jSaver.from_conn_string()` is an `@asynccontextmanager` that creates a driver, yields the saver, and closes on exit. This is the exact same pattern as `AsyncPostgresSaver.from_conn_string()`. Our per-request context-manager acquisition model works unchanged.

2. **Same base class** — Both `AsyncNeo4jSaver` and `AsyncPostgresSaver` inherit from `BaseCheckpointSaver[str]`. The graph compilation call sites (`builder.compile(checkpointer=...)`) are already backend-agnostic.

3. **Different auth model** — Postgres embeds credentials in the connection URL (`postgresql://user:pass@host/db`). Neo4j requires a separate bolt URI + `auth=(username, password)` tuple. The provider abstraction **must not** assume a single connection-string config shape.

4. **Same `setup()` semantics** — Both call `await saver.setup()` for idempotent schema/index creation. The provider contract should include setup responsibility.

5. **No Neo4j store equivalent** — Only the checkpointer is available from this package. The `AsyncPostgresStore` has no Neo4j counterpart yet. This means the store abstraction stays separate and is out of scope.

These findings mean the abstraction shape is well-constrained: a per-request async context manager factory, parameterized by backend-specific config, yielding a `BaseCheckpointSaver[str]` (or `None` for disabled persistence).

## Acceptance Criteria
- [ ] Current request-scoped Postgres checkpointer behavior is preserved.
- [ ] Runtime code no longer depends directly on the concrete Postgres saver construction at the main call site.
- [ ] A decorator/provider abstraction exists with names that are backend-agnostic and descriptive.
- [ ] The default selected implementation is the current Postgres checkpointer.
- [ ] The design leaves a clean extension point for `AsyncNeo4jSaver` from `langgraph-checkpoint-neo4j`.
- [ ] Error behavior for “database disabled” remains backward compatible.
- [ ] Public functions/classes added by this task have docstrings and examples where non-trivial.
- [ ] Tests cover the selection/delegation behavior and the no-database path.

---

## Approach
Start with the smallest viable refactor.

Instead of changing graph logic, checkpoint semantics, or persistence models, introduce a thin abstraction around checkpointer acquisition. The first implementation should simply delegate to the existing Postgres saver creation path. That gives the release a stable internal seam without taking on Neo4j integration risk yet.

### Proposed shape
- Introduce a backend-agnostic provider/decorator module near the runtime persistence code.
- Keep the existing Postgres-specific creation logic as one concrete implementation.
- Add a selector that currently resolves to Postgres by default.
- Update the runtime call site to use the abstraction instead of the concrete Postgres function directly.
- The abstraction must return an `@asynccontextmanager` yielding `BaseCheckpointSaver[str] | None` — this is the common type for both `AsyncPostgresSaver` and `AsyncNeo4jSaver`.
- Provider config must accommodate different auth models:
  - **Postgres**: single `DATABASE_URL` connection string with embedded credentials
  - **Neo4j**: separate bolt URI (`NEO4J_URI`) + auth tuple (`NEO4J_USERNAME`, `NEO4J_PASSWORD`)
- Add tests for:
  - default backend selection
  - delegation to Postgres implementation
  - disabled database returning `None`
  - future-invalid backend value failing clearly, if config is introduced now

### Why this shape
This keeps the change narrowly scoped and reviewable. It also avoids the main failure mode here: over-designing a "pluggable" system that is not actually needed for this release. The confirmed API surface of `langgraph-checkpoint-neo4j` validates this shape — both backends use the same context-manager factory pattern, same base class, and same graph injection interface.

### Likely file touch points
- `apps/python/src/server/database.py` — existing `checkpointer()` function stays as the Postgres concrete implementation
- possible new module such as:
  - `apps/python/src/server/checkpointing.py`, or
  - `apps/python/src/server/checkpointer_provider.py`
- `apps/python/src/server/agent.py` — update to use provider abstraction instead of direct `database.checkpointer` import
- Python tests covering runtime persistence wiring

### Provider contract type signature (informed by source analysis)

Both backends expose the same async context manager shape:

```
# AsyncPostgresSaver (current):
AsyncPostgresSaver.from_conn_string(database_url) -> AsyncContextManager[AsyncPostgresSaver]

# AsyncNeo4jSaver (new, from langgraph-checkpoint-neo4j v0.0.0):
AsyncNeo4jSaver.from_conn_string(neo4j_uri, auth=(user, pass)) -> AsyncContextManager[AsyncNeo4jSaver]
```

Both inherit `BaseCheckpointSaver[str]`, so the abstraction's yield type is `BaseCheckpointSaver[str] | None`.

---

## Implementation Plan

### Step 1: Identify and isolate current concrete behavior
- Confirm the exact runtime path that creates the request-scoped checkpointer.
- Treat the current Postgres saver context-manager behavior as the compatibility baseline.
- Preserve event-loop safety and per-request lifecycle guarantees.

### Step 2: Introduce backend-agnostic abstraction
- Add a descriptive provider/decorator API for acquiring a checkpointer.
- Keep the first concrete backend implementation as the current Postgres saver.
- Avoid introducing unnecessary inheritance or overly generic interfaces.

### Step 3: Route runtime through the abstraction
- Replace direct import/usage at the main runtime call site with the new provider/decorator entry point.
- Keep graph factory signatures unchanged: `checkpointer=...`.

### Step 4: Add tests
- Verify the abstraction resolves to the Postgres implementation by default.
- Verify disabled persistence still yields `None`.
- Verify no behavior change in runtime-facing code paths.
- Add targeted tests rather than broad integration churn.

### Step 5: Defer Neo4j backend implementation cleanly
- Document the expected follow-up seam for the Neo4j Postgres checkpointer.
- Do not partially implement speculative backend logic in this task unless it is required for config validation.

---

## Notes & Discoveries

### Session Log
| Date | Summary |
|------|---------|
| 2026-03-26 | Task created for Postgres-first extraction of LangGraph checkpointer wiring behind a decorator/provider seam for upcoming release. |
| 2026-03-26 | Existing runtime design already uses request-scoped Postgres saver creation; this task should preserve that behavior and only refactor the boundary. |
| 2026-03-26 | **IMPLEMENTATION COMPLETE.** All 5 steps executed. Details below. |

### Implementation Session (2026-03-26)

#### Files Created
- **`apps/python/src/server/checkpointer_provider.py`** (193 lines) — decorator-based checkpointer provider registry
  - `register_checkpointer_provider(name, *, default=False)` — decorator to register a named async context manager factory
  - `get_registered_providers()` — sorted list of registered provider names
  - `get_active_provider_name()` — reads `CHECKPOINTER_PROVIDER` env var, falls back to default (`"postgres"`)
  - `resolve_checkpointer_provider()` — fail-fast lookup of the active provider factory; raises `ValueError` for unknown names
  - `create_checkpointer()` — **primary runtime entry point**: `@asynccontextmanager` that delegates to the active provider
  - `_reset_registry()` — test-only helper to clear state between tests
  - Eager import of `server.database` at module bottom ensures Postgres provider is always registered on first import

- **`apps/python/src/server/tests/test_checkpointer_provider.py`** (452 lines, **39 tests**)
  - `TestRegisterCheckpointerProvider` (8 tests) — registration, default flag, overwrite, empty name, decorator syntax
  - `TestGetRegisteredProviders` (2 tests) — empty state, alphabetical sorting
  - `TestGetActiveProviderName` (7 tests) — default, env var, whitespace stripping, custom default, env override
  - `TestResolveCheckpointerProvider` (5 tests) — resolution, env-based switching, unknown name error, error message content
  - `TestCreateCheckpointer` (7 tests) — default provider yield, None for disabled, env switching, cleanup, cleanup on exception, sequential acquisitions
  - `TestResetRegistry` (2 tests) — clears providers, resets default name
  - `TestPostgresProviderRegistration` (4 tests) — import-based registration, default, yields None without DATABASE_URL, resolves to `database.checkpointer`
  - `TestEdgeCases` (4 tests) — special chars in names, case sensitivity, factory exception propagation

#### Files Modified
- **`apps/python/src/server/database.py`** — 2 lines changed:
  - Added `from server.checkpointer_provider import register_checkpointer_provider` import (line 62)
  - Added `@register_checkpointer_provider("postgres", default=True)` decorator above `@asynccontextmanager` on `checkpointer()` (line 210)
  - Function body, docstring, and all other code **unchanged**

- **`apps/python/src/server/routes/streams.py`** — 1 import line changed:
  - `from server.database import checkpointer as create_checkpointer, store as create_store`
  - → `from server.checkpointer_provider import create_checkpointer` + `from server.database import store as create_store`
  - All call sites unchanged (variable name `create_checkpointer` preserved)

- **`apps/python/src/server/agent.py`** — import block inside `execute_agent_run()` changed:
  - `from server.database import (checkpointer as create_checkpointer, store as create_store,)`
  - → `from server.checkpointer_provider import (create_checkpointer,)` + `from server.database import (store as create_store,)`
  - All call sites unchanged

#### Test Results
- **39 new tests** — all pass
- **1088 total tests** in `src/server/tests/` — all pass, 34 skipped (Postgres integration)
- **6 tests** in `tests/` — all pass, 1 skipped
- **0 regressions**
- Lint: `ruff check` + `ruff format --check` — all clean

#### Key Design Decisions Made During Implementation
1. **Eager import pattern**: `server.checkpointer_provider` imports `server.database` at module bottom to ensure Postgres provider is always registered. Circular import is safe because `register_checkpointer_provider` is fully defined before the eager import triggers `database.py`'s decorator call.
2. **Autouse fixture teardown re-registers**: The test fixture `clean_registry` calls `_reset_registry()` + re-registers the Postgres provider in teardown, preventing test ordering issues where later test files (e.g. `test_streams.py`) would find an empty registry.
3. **`CheckpointerFactory` type alias**: `Callable[[], AsyncGenerator[Any, None]]` — intentionally uses `Any` instead of `BaseCheckpointSaver[str]` to avoid forcing a runtime import of langgraph checkpoint internals at module level.
4. **Provider resolution is per-request**: `create_checkpointer()` calls `resolve_checkpointer_provider()` each time, reading the env var fresh. This means `CHECKPOINTER_PROVIDER` can theoretically change between requests (useful for testing, not recommended in production).

### Current Understanding
- The runtime currently injects persistence into graph construction rather than having graphs construct persistence themselves.
- The current Postgres approach exists for a real reason: request-scoped creation avoids cross-event-loop issues.
- That means any abstraction must preserve **per-request acquisition**, not accidentally introduce shared async state.
- **Confirmed (2026-03-26)**: The Neo4j checkpointer uses the identical per-request `@asynccontextmanager` pattern — no lifecycle mismatch exists. The `AsyncNeo4jSaver.from_conn_string()` creates a driver per-context and closes it on exit, exactly like `AsyncPostgresSaver.from_conn_string()`.
- The `langgraph-checkpoint-neo4j` package is v0.0.0 (alpha), authored by the same developer. Conformance tests pass, but it's first release — expect rough edges.
- **Implemented (2026-03-26)**: The provider abstraction is now live. Postgres is registered as default. All runtime call sites use `create_checkpointer()` from the provider module. 39 new tests pass. 0 regressions across 1088 existing tests.

### Design Constraints
- Do not change graph factory contracts.
- Do not introduce shared async locks/pools in the abstraction unless already proven safe.
- Do not bury backend selection in confusing decorators if a simple provider function is enough.
- Naming matters here: avoid vague names like `utils` or single-letter abstractions.
- Provider config must accommodate Postgres's single-URL model AND Neo4j's separate URI + auth-tuple model.
- The `store` abstraction stays separate — no Neo4j store equivalent exists in `langgraph-checkpoint-neo4j`.

---

## Blockers & Dependencies

| Blocker/Dependency | Status | Resolution |
|--------------------|--------|------------|
| Goal 49 parent scratchpad creation | ✅ Done | Parent goal scratchpad created with full Neo4j package research |
| Exact backend selection mechanism decision | ✅ Done | `CHECKPOINTER_PROVIDER` env var with `"postgres"` default; implemented in `checkpointer_provider.py` |
| Neo4j checkpointer API shape | ✅ Resolved | `AsyncNeo4jSaver.from_conn_string(uri, auth=(user, pass))` confirmed from source; identical lifecycle to Postgres |
| `langgraph-checkpoint-neo4j` v0.0.0 on PyPI | ✅ Confirmed | Published 2026-03-26; deps: `langgraph-checkpoint>=2.0.0`, `neo4j>=5.0.0` |

---

## Risks & Tradeoffs

| Risk | Impact | Likelihood | Mitigation |
|------|--------|------------|------------|
| Over-engineering the abstraction before release | High | Medium | Keep a thin provider/decorator seam with one concrete backend |
| Breaking event-loop safety by introducing shared state | High | Medium | Preserve per-request context-manager creation model |
| Naming the abstraction too specifically to Postgres | Medium | High | Use backend-agnostic names for the abstraction entry point |
| Adding config switching too early | Medium | Medium | Default to current Postgres behavior and defer dynamic switching unless required |
| Shipping a "decorator" that obscures control flow | Medium | Medium | Prefer explicit wrapper/provider behavior with clear docstrings |
| Abstraction doesn't accommodate Neo4j's separate auth model | Medium | **Certain** | Design provider config to accept backend-specific params, not just a single URL string |
| v0.0.0 Neo4j package has undiscovered bugs | Medium | Medium | Conformance tests pass; same author controls both repos; can hotfix quickly |

---

## Commands & Snippets
Useful validation commands once implementation begins:

```/dev/null/commands.sh#L1-3
uv run pytest apps/python/tests
uv run ruff check . --fix --unsafe-fixes
uv run ruff format .
```

Potential conceptual seam only, not final code:

```/dev/null/example.py#L1-8
@asynccontextmanager
async def create_graph_checkpointer():
    async with create_selected_checkpointer() as checkpointer:
        yield checkpointer
```

---

## Verification
Confirm the task is complete when:

- ✅ runtime uses the new abstraction entry point (`streams.py`, `agent.py` both import from `checkpointer_provider`)
- ✅ default behavior still uses current Postgres saver (39 tests confirm, including `TestPostgresProviderRegistration`)
- ✅ no-database mode still behaves as before (`test_postgres_provider_yields_none_without_database_url`)
- ✅ targeted tests pass (39/39)
- ✅ full test suite passes (1088 passed, 34 skipped, 0 failed)
- ✅ linting passes (`ruff check` + `ruff format --check` clean)

Verification commands run:

```/dev/null/verification.sh#L1-5
cd apps/python && uv run pytest src/server/tests/test_checkpointer_provider.py -v  # 39 passed
cd apps/python && uv run pytest src/server/tests/ -q                               # 1088 passed, 34 skipped
cd apps/python && uv run pytest tests/ -q                                           # 6 passed, 1 skipped
cd apps/python && uv run ruff check src/server/checkpointer_provider.py src/server/database.py src/server/agent.py src/server/routes/streams.py src/server/tests/test_checkpointer_provider.py  # All checks passed
cd apps/python && uv run ruff format --check src/server/checkpointer_provider.py src/server/database.py src/server/agent.py src/server/routes/streams.py src/server/tests/test_checkpointer_provider.py  # 5 files already formatted
```

---

## Related
- **Parent Goal:** [Goal 49 — Checkpointer Provider Abstraction](../scratchpad.md)
- **Next Task:** Task-03 — Add Neo4j provider using `langgraph-checkpoint-neo4j` v0.0.0
- **Related Existing Goal:** `Goal 12: Postgres Persistence`
- **External Links:**
  - LangGraph Postgres saver/store docs
  - [`langgraph-checkpoint-neo4j` on PyPI](https://pypi.org/project/langgraph-checkpoint-neo4j/) — v0.0.0
  - [`langgraph-checkpoint-neo4j` source](https://github.com/l4b4r4b4b4/langgraph-checkpoint-neo4j) — Python + TS monorepo
  - Key source files for Neo4j provider integration:
    - `packages/python/src/langgraph/checkpoint/neo4j/aio.py` — `AsyncNeo4jSaver` (18 KB)
    - `packages/python/src/langgraph/checkpoint/neo4j/__init__.py` — `Neo4jSaver` (17.6 KB)
    - `packages/python/src/langgraph/checkpoint/neo4j/base.py` — Cypher queries, migrations, serde helpers (18.3 KB)

## Neo4j Package Quick Reference (for Task-03 implementation)

| Item | Value |
|------|-------|
| **PyPI** | `langgraph-checkpoint-neo4j` v0.0.0 |
| **Import (async)** | `from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver` |
| **Import (sync)** | `from langgraph.checkpoint.neo4j import Neo4jSaver` |
| **Factory** | `AsyncNeo4jSaver.from_conn_string("bolt://host:7687", auth=("neo4j", "pass"))` |
| **Base class** | `BaseCheckpointSaver[str]` (same as Postgres) |
| **Lifecycle** | `@asynccontextmanager` — creates driver, yields saver, closes driver |
| **Setup** | `await saver.setup()` — idempotent, migration-tracked via `CheckpointMigration` nodes |
| **Storage model** | 3 node types: `Checkpoint`, `CheckpointBlob`, `CheckpointWrite` |
| **Neo4j driver dep** | `neo4j>=5.0.0` (resolves to 6.1.0, pulls `pytz`) |
| **Conformance** | Passes official LangGraph conformance test suite |
| **Docker dev** | `docker compose up -d` in checkpointer repo → Neo4j 5 Community on `bolt://localhost:7387` |