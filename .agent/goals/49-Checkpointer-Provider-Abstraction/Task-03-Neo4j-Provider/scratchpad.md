# Task-03: Add Neo4j Provider Using `langgraph-checkpoint-neo4j` v0.0.0

## Status
- [ ] Not Started
- [ ] In Progress
- [ ] Blocked
- [x] Complete

## Objective
Add a Neo4j checkpointer provider to the runtime using the `langgraph-checkpoint-neo4j` package (v0.0.0), registered via the decorator-based provider abstraction from Task-01. The provider is selectable at runtime via `CHECKPOINTER_PROVIDER=neo4j` with zero graph code changes.

---

## Context
Task-01 shipped the provider abstraction with Postgres as the sole registered backend. This task adds the second backend — Neo4j — using the `langgraph-checkpoint-neo4j` package published to PyPI by the same author (`l4b4r4b4b4`). The package provides `AsyncNeo4jSaver`, a full `BaseCheckpointSaver[str]` implementation that passes the official LangGraph conformance test suite and uses the identical `@asynccontextmanager` lifecycle pattern as the Postgres saver.

### Key Package Facts (from Goal 49 research)
- **PyPI**: `langgraph-checkpoint-neo4j` v0.0.0
- **Import**: `from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver`
- **Factory**: `AsyncNeo4jSaver.from_conn_string("bolt://host:7687", auth=("neo4j", "pass"))`
- **Base class**: `BaseCheckpointSaver[str]` (same as Postgres)
- **Lifecycle**: `@asynccontextmanager` — creates driver, yields saver, closes driver
- **Auth difference**: Requires separate bolt URI + `auth=(username, password)` tuple (Postgres embeds creds in URL)
- **Setup**: `await saver.setup()` — idempotent, migration-tracked via `CheckpointMigration` nodes

## Acceptance Criteria
- [x] `langgraph-checkpoint-neo4j` added as a runtime dependency
- [x] `Neo4jConfig` dataclass exists in `server/config.py` with `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` env vars
- [x] `Neo4jConfig` wired into the main `Config` dataclass
- [x] `server/neo4j_checkpointer.py` module implements the Neo4j provider with `initialize_neo4j()`, `shutdown_neo4j()`, and `neo4j_checkpointer()` context manager
- [x] Neo4j provider registered via `@register_checkpointer_provider("neo4j")`
- [x] Neo4j provider eagerly imported in `checkpointer_provider.py` so it is always available
- [x] `app.py` calls `initialize_neo4j()` at startup and `shutdown_neo4j()` at shutdown
- [x] `/health` and `/info` endpoints report Neo4j checkpointer status
- [x] Provider yields `None` when `NEO4J_URI` is not set (matches Postgres disabled behavior)
- [x] Tests cover config, registration, lifecycle, accessors, context manager, provider switching, and error paths
- [x] All existing tests pass (0 regressions)
- [x] Lint clean

---

## Approach
Mirror the existing Postgres provider's architectural patterns exactly:
1. Add `Neo4jConfig` to `server/config.py` (same pattern as `DatabaseConfig`)
2. Create `server/neo4j_checkpointer.py` (same pattern as `server/database.py` checkpointer section)
3. Register the provider with the decorator from Task-01
4. Wire initialization into `app.py` startup/shutdown hooks
5. Add tests that mock the Neo4j driver (no real Neo4j needed)

---

## Implementation Session (2026-03-26)

### Files Created
- **`apps/python/src/server/neo4j_checkpointer.py`** (191 lines) — Neo4j checkpointer provider module
  - `initialize_neo4j()` — reads config, probes connectivity via `_probe_and_setup()`, sets module state
  - `shutdown_neo4j()` — resets module state (safe to call anytime)
  - `is_neo4j_enabled()` / `get_neo4j_uri()` — accessors
  - `neo4j_checkpointer()` — `@asynccontextmanager` registered as `"neo4j"` provider; yields `AsyncNeo4jSaver` or `None`
  - `_probe_and_setup()` — creates temporary saver, calls `setup()` for idempotent index/constraint creation

- **`apps/python/src/server/tests/test_neo4j_checkpointer.py`** (642 lines, **31 tests**)
  - `TestNeo4jConfig` (7 tests) — defaults, `is_configured`, `auth` property, `from_env`
  - `TestNeo4jConfigInAppConfig` (3 tests) — wired into `Config`, defaults, `from_env` reads neo4j
  - `TestNeo4jProviderRegistration` (4 tests) — registered on import, not default, env var activation, resolve
  - `TestNeo4jCheckpointerContextManager` (4 tests) — yields None (3 paths), yields mocked saver
  - `TestInitializeNeo4j` (3 tests) — not configured, successful probe, connection failure
  - `TestShutdownNeo4j` (3 tests) — resets state, safe without init, safe to call twice
  - `TestNeo4jAccessors` (3 tests) — `is_neo4j_enabled`, `get_neo4j_uri`
  - `TestProviderSwitching` (4 tests) — default resolves postgres, env switches to neo4j, both listed, neo4j yields None without init

### Files Modified
- **`apps/python/src/server/config.py`** — Added `Neo4jConfig` dataclass (56 lines) with `uri`, `username`, `password`, `is_configured`, `auth` property, `from_env()`. Added `neo4j` field to `Config` dataclass and `Config.from_env()`.

- **`apps/python/src/server/checkpointer_provider.py`** — Added eager import of `server.neo4j_checkpointer` at module bottom (1 line) so the Neo4j provider is always registered.

- **`apps/python/src/server/app.py`** — Added `initialize_neo4j()` call in startup handler, `shutdown_neo4j()` in shutdown handler, Neo4j status in `/health` and `/info` endpoints.

- **`apps/python/pyproject.toml`** — Added `langgraph-checkpoint-neo4j` dependency (via `uv add`).

- **`apps/python/uv.lock`** — Updated with `langgraph-checkpoint-neo4j==0.0.0` and `neo4j==6.1.0`.

### Dependency Addition
```
uv add langgraph-checkpoint-neo4j
# Resolved: langgraph-checkpoint-neo4j==0.0.0, neo4j==6.1.0
```

### Test Results
- **31 new tests** — all pass
- **1119 total** in `src/server/tests/` — all pass, 34 skipped, **0 regressions**
- Lint: `ruff check` + `ruff format --check` — all clean

### Key Design Decisions
1. **Module-level state pattern**: `_neo4j_uri`, `_neo4j_auth`, `_initialized` — mirrors `server/database.py` exactly. No shared async locks or pools.
2. **Per-request lifecycle**: `neo4j_checkpointer()` creates a fresh `AsyncNeo4jSaver` via `from_conn_string()` on each call — same event-loop safety as Postgres.
3. **Lazy import**: `AsyncNeo4jSaver` is imported inside `neo4j_checkpointer()` and `_probe_and_setup()`, not at module level. This prevents import errors if the package isn't installed (graceful degradation).
4. **Startup probe**: `initialize_neo4j()` calls `_probe_and_setup()` which creates a temporary saver and runs `setup()` to create indexes/constraints. Failures are caught and logged — the server continues without Neo4j persistence.
5. **Auth model**: `Neo4jConfig.auth` property returns `(username, password)` tuple, cleanly separating the bolt URI from credentials. This is the key difference from Postgres where credentials are embedded in the connection string.
6. **Health endpoint**: `/health` now reports `checkpointer: "neo4j" | "postgres" | "none"` and `/info` includes `neo4j_configured` and `neo4j_connected` fields.

---

## Environment Variables

| Variable | Purpose | Default | Required |
|----------|---------|---------|----------|
| `CHECKPOINTER_PROVIDER` | Select active checkpointer backend | `postgres` | No |
| `NEO4J_URI` | Neo4j bolt connection URI | (empty — disabled) | Only if `CHECKPOINTER_PROVIDER=neo4j` |
| `NEO4J_USERNAME` | Neo4j authentication username | `neo4j` | No |
| `NEO4J_PASSWORD` | Neo4j authentication password | (empty) | Yes, if `NEO4J_URI` is set |

### Example Usage
```
# Switch to Neo4j checkpointer
export CHECKPOINTER_PROVIDER=neo4j
export NEO4J_URI=bolt://localhost:7687
export NEO4J_USERNAME=neo4j
export NEO4J_PASSWORD=password

# Or keep Postgres (default — no changes needed)
# export CHECKPOINTER_PROVIDER=postgres  # optional, this is the default
# export DATABASE_URL=postgresql://user:pass@host:5432/db
```

---

## Verification
- ✅ `langgraph-checkpoint-neo4j` installed (`uv add` succeeded, resolves to v0.0.0 + neo4j 6.1.0)
- ✅ Both providers registered (`get_registered_providers()` returns `['neo4j', 'postgres']`)
- ✅ Default still resolves to Postgres (no behavior change without env var)
- ✅ `CHECKPOINTER_PROVIDER=neo4j` switches to Neo4j provider
- ✅ Neo4j provider yields `None` when `NEO4J_URI` is not set
- ✅ Neo4j provider yields mocked `AsyncNeo4jSaver` when configured
- ✅ `initialize_neo4j()` succeeds with mocked probe, fails gracefully on connection error
- ✅ `shutdown_neo4j()` is safe to call anytime
- ✅ `/health` reports correct checkpointer backend
- ✅ 31 new tests pass
- ✅ 1119 total tests pass, 0 regressions
- ✅ Lint clean

---

## Task-04 Handoff Note

### Recommended Next Step
Task-04 should focus on release validation and operator-facing documentation rather than more abstraction work.

### Suggested Task-04 Scope
1. **Live validation against a real Neo4j instance**
   - Run the runtime with `CHECKPOINTER_PROVIDER=neo4j`
   - Verify thread persistence across restarts
   - Verify the active checkpointer is reflected correctly in `/health` and `/info`
   - Verify behavior when Neo4j is unavailable or partially configured

2. **Release / deployment documentation**
   - Document provider switching with:
     - `CHECKPOINTER_PROVIDER`
     - `NEO4J_URI`
     - `NEO4J_USERNAME`
     - `NEO4J_PASSWORD`
   - Document that Postgres remains the default provider
   - Document that the store layer is still separate and was not migrated to Neo4j

3. **Startup hardening review**
   - Decide whether invalid Neo4j config should remain non-fatal or become fail-fast when `CHECKPOINTER_PROVIDER=neo4j`
   - Consider stronger startup logging for the active checkpointer provider
   - Consider validating provider selection at startup instead of first use

### Important Context for the Next Session
- Task-01 and Task-03 are complete
- Task-02 was effectively absorbed into Task-01 and Task-03
- Both providers are registered
- Default provider is still `postgres`
- Neo4j provider is available but should still be treated as needing real-environment validation before relying on it operationally

## Related
- **Parent Goal:** [Goal 49 — Checkpointer Provider Abstraction](../scratchpad.md)
- **Previous Task:** [Task-01 — Postgres-First Decorator Extraction](../Task-01-Postgres-Decorator-Extraction/scratchpad.md)
- **Next Task:** Task-04 — validation, release docs, and startup hardening review
- **Package**: [`langgraph-checkpoint-neo4j`](https://pypi.org/project/langgraph-checkpoint-neo4j/) v0.0.0
- **Package Repo**: [`l4b4r4b4b4/langgraph-checkpoint-neo4j`](https://github.com/l4b4r4b4b4/langgraph-checkpoint-neo4j)