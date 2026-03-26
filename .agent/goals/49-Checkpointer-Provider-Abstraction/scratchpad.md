# Goal 49: Checkpointer Provider Abstraction

> **Status**: 🟡 In Progress
> **Priority**: P0 (Critical)
> **Created**: 2026-03-26
> **Updated**: 2026-03-26 (Task-01 ✅, Task-03 ✅ Complete)
> **Package**: [`langgraph-checkpoint-neo4j`](https://pypi.org/project/langgraph-checkpoint-neo4j/) v0.0.0 on PyPI
> **Repo**: [`l4b4r4b4b4/langgraph-checkpoint-neo4j`](https://github.com/l4b4r4b4b4/langgraph-checkpoint-neo4j)

## Overview

Factor out LangGraph checkpointer creation behind a provider abstraction so the runtime can switch persistence implementations without changing graph-building call sites. The immediate target is the **current Postgres checkpointer path** already used for chat and graph state persistence. The follow-up target is a **new Neo4j-backed Postgres-compatible checkpointer** that can be selected via a decorator-based registration/switching mechanism.

This goal exists because the current runtime injects the checkpointer directly from `server.database`, which is fine for one backend but brittle for an imminent release that needs a stable extension point. The first version should preserve today's Postgres behavior exactly, then make backend switching possible with minimal surface-area change.

## Success Criteria

- [x] A dedicated checkpointer provider abstraction exists for runtime persistence
- [x] Existing Postgres checkpointer behavior remains the default and is fully preserved
- [x] Graph construction call sites do not need backend-specific logic
- [x] A decorator-based registration mechanism exists for selecting a checkpointer provider
- [x] Provider selection is configurable via environment/config, not hardcoded in graph code
- [x] Chat persistence and graph state persistence continue to work with the current Postgres implementation
- [x] The abstraction is shaped so a Neo4j Postgres-compatible provider can be added next without refactoring call sites again
- [x] Tests cover provider resolution, default behavior, and failure paths
- [x] Release risk is kept low enough for an imminent version cut

## Context & Background

The Python runtime currently builds per-request persistence using the Postgres checkpointer from `server.database`. That design solved the event-loop safety problem correctly by using per-request context managers instead of shared async objects. The problem now is not correctness of Postgres persistence; it is **coupling**.

Right now, the runtime effectively assumes one persistence backend:

- `server.agent` imports and uses the current checkpointer creation path directly
- graph factories accept an injected `checkpointer`, which is good
- backend selection happens outside the graphs, but still in a way that is too concrete
- there is no clean provider registry or abstraction boundary for swapping implementations

That is acceptable for a single backend, but weak for a release where you want to introduce a second provider soon after. If you bolt Neo4j support on top of the current design in a hurry, the likely result is duplicated branching logic, environment sprawl, and fragile runtime behavior.

The immediate priority is therefore conservative:

1. preserve the current Postgres checkpointer path,
2. extract a narrow abstraction,
3. make the runtime consume that abstraction,
4. only then add the Neo4j-backed provider.

### Neo4j Checkpointer Package — Research Findings (2026-03-26)

The `langgraph-checkpoint-neo4j` package (v0.0.0) has been published to PyPI by the same author (Lucas Hänke de Cansino / `l4b4r4b4b4`). This is **your own package** — so full source access and alignment is guaranteed.

#### Package Identity

| Field | Value |
|-------|-------|
| **PyPI name** | `langgraph-checkpoint-neo4j` |
| **Version** | `0.0.0` (first release, alpha) |
| **Python** | `>=3.11, <4.0` (compatible with runtime's `>=3.11.0, <3.13`) |
| **License** | MIT |
| **Repo** | `github.com/l4b4r4b4b4/langgraph-checkpoint-neo4j` |
| **Distributions** | sdist + bdist_wheel (py3) |
| **Namespace** | `langgraph.checkpoint.neo4j` (mirrors `langgraph.checkpoint.postgres`) |

#### Runtime Dependencies (2 direct, 21 total)

| Dependency | Version | Notes |
|-----------|---------|-------|
| `langgraph-checkpoint` | `>=2.0.0` (resolves to `4.0.1`) | Same base class as Postgres checkpointer |
| `neo4j` | `>=5.0.0` (resolves to `6.1.0`) | Official Neo4j Python driver; pulls `pytz` |

**Transitive tree**: 21 packages total (depth 4). Shares `langchain-core`, `langsmith`, `pydantic`, `ormsgpack`, etc. with the runtime — no new heavy dependencies beyond `neo4j` + `pytz`.

#### Architecture — Drop-in Replacement Design

The package follows the same structural pattern as `langgraph-checkpoint-postgres`:

| Aspect | Postgres Checkpointer | Neo4j Checkpointer |
|--------|----------------------|-------------------|
| **Base class** | `BaseCheckpointSaver[str]` | `BaseCheckpointSaver[str]` (same) |
| **Sync class** | `PostgresSaver` | `Neo4jSaver` |
| **Async class** | `AsyncPostgresSaver` | `AsyncNeo4jSaver` |
| **Import path** | `langgraph.checkpoint.postgres` / `.aio` | `langgraph.checkpoint.neo4j` / `.aio` |
| **Factory method** | `from_conn_string(conn_string)` | `from_conn_string(conn_string, auth=(...))` |
| **Context manager** | `async with ... as saver` | `async with ... as saver` (same pattern) |
| **Setup** | `await saver.setup()` | `await saver.setup()` (idempotent migrations) |
| **Storage model** | 3 SQL tables | 3 Neo4j node types (Checkpoint, CheckpointBlob, CheckpointWrite) |
| **Conformance** | Official LangGraph tests | Passes official conformance test suite |
| **Thread delete** | `delete_thread(thread_id)` | `adelete_thread(thread_id)` / `delete_thread(thread_id)` |

#### Key Source Files (in `packages/python/src/langgraph/checkpoint/neo4j/`)

| File | Size | Purpose |
|------|------|---------|
| `__init__.py` | 17.6 KB | Sync `Neo4jSaver` — full `BaseCheckpointSaver` implementation |
| `aio.py` | 18.0 KB | Async `AsyncNeo4jSaver` — full async `BaseCheckpointSaver` implementation |
| `base.py` | 18.3 KB | Shared Cypher queries, migrations (5 versions), serde helpers (`_dump_blobs`, `_load_blobs`, `_dump_writes`, `_load_writes`, `_migrate_pending_sends`) |
| `py.typed` | 0 | PEP 561 marker |

#### Lifecycle Compatibility Assessment

**Critical finding**: The `AsyncNeo4jSaver.from_conn_string()` factory uses the exact same pattern as `AsyncPostgresSaver.from_conn_string()` — an `@asynccontextmanager` that creates a driver, yields the saver, and closes on exit. This means our per-request context-manager acquisition model in `server/database.py` can be replicated 1:1 for Neo4j.

```
# Current Postgres pattern (server/database.py):
async with AsyncPostgresSaver.from_conn_string(_database_url) as saver:
    yield saver

# Neo4j equivalent (same shape):
async with AsyncNeo4jSaver.from_conn_string(_neo4j_url, auth=(_neo4j_user, _neo4j_pass)) as saver:
    yield saver
```

**Auth difference**: Neo4j requires an `auth=(username, password)` tuple alongside the connection URI (bolt://), whereas Postgres embeds credentials in the connection string. The provider abstraction must accommodate this.

#### Neo4j Dev Infrastructure

The package repo includes a `docker-compose.yml` with:
- Neo4j 5 Community Edition on `bolt://localhost:7387` (mapped from internal 7687)
- HTTP browser on `localhost:7373` (mapped from internal 7474)
- Default credentials: `neo4j`/`password`
- Optional vLLM Ministral service for local AI testing

#### Monorepo Structure

The `langgraph-checkpoint-neo4j` repo is a **dual-language monorepo** (Python + TypeScript):
- `packages/python/` — Python package (`langgraph-checkpoint-neo4j`)
- `packages/ts/` — TypeScript package (`@langgraph/checkpoint-neo4j`)
- `vendor/` — Git submodules of official LangGraph repos (reference implementations)
- Uses Bun workspace, Nix flake, Lefthook — same tooling as this runtime

#### Dependency Compatibility with fractal-agents-runtime

| Runtime Dependency | Version | Neo4j Package Needs | Compatible? |
|-------------------|---------|-------------------|-------------|
| `langgraph-checkpoint-postgres` | `>=3.0.4` | N/A (separate backend) | ✅ No conflict |
| `langgraph` | `>=1.0.8` | Not a direct dep, but `langgraph-checkpoint>=2.0.0` | ✅ Compatible |
| `langchain-core` | `>=1.2.11` | Transitive via `langgraph-checkpoint` | ✅ Same chain |
| Python | `>=3.11.0, <3.13` | `>=3.11, <4.0` | ✅ Overlaps at 3.11, 3.12 |

**New dependency introduced**: `neo4j>=5.0.0` (+ `pytz`). This is the only net-new package tree.

## Constraints & Requirements

- **Hard Requirements**
  - Preserve current Postgres runtime behavior first
  - Do not break existing chat/thread persistence semantics
  - Do not push backend-specific logic into graph modules
  - Use environment/config-driven provider selection
  - Keep changes reviewable and low-risk for a release in the next hour
  - Maintain clear docstrings for public APIs
  - Avoid event-loop-bound shared state regressions
  - Keep naming explicit and descriptive
  - Neo4j auth requires `(username, password)` tuple separate from URI — provider config must accommodate this

- **Soft Requirements**
  - Prefer a small provider protocol/factory over a large abstraction hierarchy
  - Prefer additive changes over deep rewrites
  - Keep defaulting behavior obvious and safe
  - Add logging that identifies which provider is active without exposing secrets
  - Neo4j provider should call `await saver.setup()` for idempotent schema/index creation (same as Postgres)

- **Out of Scope (for Task-01 and Task-02)**
  - Neo4j store implementation (only checkpointer, not `AsyncPostgresStore` equivalent)
  - TS runtime Neo4j integration (separate goal if needed)
  - Neo4j-specific graph query features (knowledge graph integration)
  - Broad persistence architecture cleanup unrelated to provider switching

## Approach

Create a thin runtime-level checkpointer provider abstraction that returns the same kind of async context-managed object the runtime already expects. Start by wrapping the existing Postgres implementation as the default provider. Add a decorator-based registry so additional providers can self-register cleanly. Then change the runtime call site to resolve the active provider instead of importing the concrete Postgres path directly.

The design should stay intentionally narrow:

1. **Provider contract**
   - resolve provider by configured name
   - create per-request checkpointer context manager
   - keep return type compatible with existing LangGraph invocation flow

2. **Decorator-based registration**
   - register providers by name
   - allow default provider designation
   - validate unknown provider names early with clear errors

3. **Configuration**
   - default to current Postgres provider
   - allow switching later without changing graph code

4. **Migration strategy**
   - implement Postgres-backed provider first
   - update runtime call site to use resolver
   - add tests
   - leave Neo4j provider as follow-up work under the same goal

## Tasks

| Task ID | Description | Status | Depends On |
|---------|-------------|--------|------------|
| Task-01 | Extract checkpointer provider abstraction around current Postgres implementation | 🟢 | - |
| Task-02 | Add configurable provider resolution and runtime integration | 🟢 Merged into Task-01 + Task-03 | Task-01 ✅ |
| Task-03 | Add Neo4j provider using `langgraph-checkpoint-neo4j` v0.0.0 (`AsyncNeo4jSaver`) | 🟢 | Task-01 ✅ |
| Task-04 | Validate persistence behavior and document provider selection for release | 🟡 Ready | Task-03 ✅ |

## Risks & Mitigations

| Risk | Impact | Likelihood | Mitigation |
|------|--------|------------|------------|
| Release-hour refactor breaks persistence | High | Medium | Keep first pass minimal; preserve Postgres behavior exactly; avoid changing graph code |
| Decorator registry adds unnecessary complexity | Medium | Medium | Keep registry tiny and purpose-built; no framework-style abstraction |
| Provider switching leaks backend-specific assumptions into runtime code | High | Medium | Restrict call sites to one resolver/factory entry point |
| Neo4j implementation needs different lifecycle semantics | Medium | **Low** | ✅ Confirmed: `AsyncNeo4jSaver.from_conn_string()` uses the exact same `@asynccontextmanager` pattern as Postgres — per-request lifecycle is identical |
| Hidden coupling to current `server.database.checkpointer()` behavior | High | Medium | Treat existing Postgres path as reference behavior and wrap it instead of rewriting it |
| Time pressure leads to under-tested config failure modes | High | High | Add focused tests for unknown provider names, default fallback, and disabled database cases |
| Neo4j auth model differs from Postgres (separate URI + auth tuple) | Medium | **Certain** | Provider config must accept `NEO4J_AUTH` or similar env vars alongside `NEO4J_URI`; not just a single `DATABASE_URL` |
| `langgraph-checkpoint-neo4j` v0.0.0 is alpha | Medium | Medium | Same author/org controls both packages; can patch quickly; conformance tests pass |
| No Neo4j store equivalent exists yet | Medium | Low | Keep store abstraction separate; only checkpointer is abstracted in this goal |

## Dependencies

- **Upstream**: Current Python runtime Postgres persistence path in `apps/python/src/server/database.py`
- **Downstream**: Neo4j-backed checkpointer integration, release hardening, future persistence extensibility

## Notes & Decisions

### Decision Log

| Date | Decision | Rationale |
|------|----------|-----------|
| 2026-03-26 | Preserve current Postgres checkpointer first | Imminent release leaves little room for broad persistence refactors |
| 2026-03-26 | Use a decorator-based provider registry | Lets new providers register cleanly without scattering conditionals |
| 2026-03-26 | Keep graph factories backend-agnostic | Graph code should receive injected persistence, not select infrastructure |
| 2026-03-26 | Default provider remains Postgres | Lowest-risk migration path and current production behavior |
| 2026-03-26 | Task-01 complete — provider abstraction shipped | 39 new tests, 1088 total pass, 0 regressions. Postgres registered as default via decorator. `streams.py` and `agent.py` use `create_checkpointer()` from provider module. |
| 2026-03-26 | Task-02 merged into Task-01 + Task-03 | Configurable provider resolution (`CHECKPOINTER_PROVIDER` env var) was implemented as part of Task-01. Runtime integration (startup/shutdown hooks, health endpoint) landed in Task-03. No standalone Task-02 deliverable needed. |
| 2026-03-26 | Task-03 complete — Neo4j provider shipped | 31 new tests, 1119 total pass, 0 regressions. `langgraph-checkpoint-neo4j` added as dependency. `Neo4jConfig` in config.py. `neo4j_checkpointer.py` with full lifecycle. `app.py` startup/shutdown hooks. `/health` and `/info` report Neo4j status. |
| 2026-03-26 | Correct package name is `langgraph-checkpoint-neo4j` | Follows LangGraph naming convention (`langgraph-checkpoint-postgres` → `langgraph-checkpoint-neo4j`) |
| 2026-03-26 | Neo4j lifecycle is compatible | `AsyncNeo4jSaver.from_conn_string()` uses identical `@asynccontextmanager` pattern — no lifecycle mismatch |
| 2026-03-26 | Neo4j auth needs separate config | Postgres embeds creds in URL; Neo4j requires `auth=(user, pass)` tuple + bolt URI separately |
| 2026-03-26 | Store abstraction stays separate | No Neo4j store equivalent exists; only checkpointer is abstracted here |

### Open Questions

- [x] ~~What should the config key be for provider selection: dedicated `CHECKPOINTER_PROVIDER` or nested database persistence config?~~ → **`CHECKPOINTER_PROVIDER` env var.** Implemented in Task-01. Defaults to `"postgres"`. Read fresh per request.
- [x] ~~Should the store provider be abstracted at the same time, or kept separate for release safety?~~ → **Kept separate.** No Neo4j store equivalent exists; only checkpointer needs abstraction.
- [x] ~~Does the Neo4j Postgres-compatible implementation fully match the lifecycle and API assumptions of the current Postgres saver?~~ → **YES.** Confirmed: identical `@asynccontextmanager` factory, same `BaseCheckpointSaver[str]` base class, same `setup()` pattern, passes conformance tests.
- [x] ~~Should unknown provider names fail fast at startup or fall back to Postgres with a warning?~~ → **Fail fast.** `resolve_checkpointer_provider()` raises `ValueError` immediately for unknown names. Implemented in Task-01.
- [ ] Do we need a no-op provider option for environments that intentionally disable persistence?
- [x] ~~What env vars for Neo4j config? Candidates: `NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD` (or `NEO4J_AUTH`)~~ → **`NEO4J_URI`, `NEO4J_USERNAME`, `NEO4J_PASSWORD`.** Implemented in Task-03 via `Neo4jConfig` dataclass.
- [x] ~~Should Neo4j provider call `setup()` automatically on first request, or require explicit initialization like Postgres does at startup?~~ → **Explicit initialization at startup.** `initialize_neo4j()` called in `app.py` startup handler, runs `_probe_and_setup()` which calls `await saver.setup()`. Same pattern as Postgres.

## Implementation Notes

### Current Known Baseline

The current Python runtime already uses the right high-level injection shape:

- graph factories accept `checkpointer` and `store`
- runtime code creates a per-request checkpointer and passes it into graph building
- the active implementation today is the Postgres saver created from the database module

That means the best insertion point is the **runtime persistence creation boundary**, not the graph layer.

### Implemented Refactor Boundary (Task-01 + Task-03 Complete)

The extraction landed as focused modules, one per provider:

**Task-01 deliverables:**
- **`server/checkpointer_provider.py`** — provider registration, resolution, and `create_checkpointer()` entry point (207 lines)
- **`server/database.py`** — Postgres provider registered via `@register_checkpointer_provider("postgres", default=True)` decorator on existing `checkpointer()` function (2 lines changed)
- **`server/routes/streams.py`** — imports `create_checkpointer` from provider module (1 line changed)
- **`server/agent.py`** — imports `create_checkpointer` from provider module (import block changed)
- **`server/tests/test_checkpointer_provider.py`** — 39 tests (452 lines)

**Task-03 deliverables:**
- **`server/neo4j_checkpointer.py`** — Neo4j provider module with `initialize_neo4j()`, `shutdown_neo4j()`, `neo4j_checkpointer()` (191 lines)
- **`server/config.py`** — `Neo4jConfig` dataclass with `uri`, `username`, `password`, `is_configured`, `auth` (56 lines added)
- **`server/app.py`** — startup/shutdown hooks for Neo4j, `/health` and `/info` updated
- **`server/tests/test_neo4j_checkpointer.py`** — 31 tests (642 lines)
- **`pyproject.toml`** + **`uv.lock`** — `langgraph-checkpoint-neo4j` dependency added

The flatter structure (one module per provider, not a sub-package) was chosen because there is only one abstraction boundary — the provider factory — and splitting it across more files would add navigational overhead without adding clarity.

### Neo4j Provider (Task-03 — Implemented)

The Neo4j provider was implemented following the exact pattern proposed during research:

```
# Actual implementation in server/neo4j_checkpointer.py
@register_checkpointer_provider("neo4j")
@asynccontextmanager
async def neo4j_checkpointer():
    if not _neo4j_uri or not _neo4j_auth:
        yield None
        return
    from langgraph.checkpoint.neo4j.aio import AsyncNeo4jSaver
    async with AsyncNeo4jSaver.from_conn_string(_neo4j_uri, auth=_neo4j_auth) as saver:
        yield saver
```

Key differences from Postgres provider (all handled):
- Connection string is a bolt:// URI, not a postgresql:// connection string
- Auth is a separate `(username, password)` tuple (not embedded in URL) → `Neo4jConfig.auth` property
- `setup()` creates Neo4j indexes/constraints (not SQL tables) — tracked via `CheckpointMigration` nodes
- No `sslmode` handling needed (Neo4j uses different TLS config)
- No psycopg dependency — uses `neo4j` driver instead
- Startup probe via `_probe_and_setup()` runs `setup()` idempotently

### Config Shape for Neo4j (Implemented)

| Env Var | Purpose | Default | Implemented In |
|---------|---------|---------|---------------|
| `NEO4J_URI` | Bolt connection URI | (empty — provider disabled if unset) | `Neo4jConfig` |
| `NEO4J_USERNAME` | Authentication username | `neo4j` | `Neo4jConfig` |
| `NEO4J_PASSWORD` | Authentication password | (empty — required if URI is set) | `Neo4jConfig` |
| `CHECKPOINTER_PROVIDER` | Provider selection | `postgres` (current default) | `checkpointer_provider.py` |

### Release Strategy

For the upcoming version, success does **not** require shipping the Neo4j provider immediately. The important thing is to ship the abstraction and keep current Postgres persistence stable. If time gets tight, the honest fallback is:

1. merge the abstraction with Postgres only,
2. cut the release,
3. land the Neo4j provider immediately after.

That is less flashy, but much safer.

### Dependency Addition (Task-03 — Done)

Added to `apps/python/pyproject.toml` via:
```
uv add langgraph-checkpoint-neo4j
# Resolved: langgraph-checkpoint-neo4j==0.0.0, neo4j==6.1.0
```
This pulled `langgraph-checkpoint-neo4j>=0.0.0` + `neo4j>=5.0.0` (resolved to 6.1.0) + `pytz`. Most transitive deps (`langchain-core`, `langgraph-checkpoint`, `pydantic`, etc.) were already present.

## Test Summary

| Task | New Tests | Total Suite | Regressions |
|------|-----------|-------------|-------------|
| Task-01 | 39 | 1088 passed, 34 skipped | 0 |
| Task-03 | 31 | 1119 passed, 34 skipped | 0 |
| Task-04 | 10 | 1129 passed, 34 skipped | 0 |
| **Combined** | **80** | **1129 passed, 34 skipped** | **0** |

## Files Modified/Created (All Tasks Combined)

### Created (5 files)
| File | Lines | Task |
|------|-------|------|
| `server/checkpointer_provider.py` | 207 | Task-01 |
| `server/neo4j_checkpointer.py` | 202 | Task-03, Task-04 |
| `server/tests/test_checkpointer_provider.py` | 452 | Task-01 |
| `server/tests/test_neo4j_checkpointer.py` | 989 | Task-03, Task-04 |
| `docs/CHECKPOINTER_PROVIDERS.md` | 334 | Task-04 |

### Modified (7 files)
| File | Change | Task |
|------|--------|------|
| `server/database.py` | +2 lines (import + decorator) | Task-01 |
| `server/routes/streams.py` | 1 import line | Task-01 |
| `server/agent.py` | import block | Task-01 |
| `server/config.py` | +56 lines (`Neo4jConfig`) + 2 lines (`Config` field) | Task-03 |
| `server/app.py` | startup/shutdown hooks, health/info endpoints, fail-fast hardening, mixed-deployment `/health` | Task-03, Task-04 |
| `server/neo4j_checkpointer.py` | degradation warning log when yielding None while active provider | Task-04 |
| `pyproject.toml` + `uv.lock` | `langgraph-checkpoint-neo4j` dependency | Task-03 |

## Progress Snapshot

### What is done
- Decorator-based checkpointer provider abstraction is live.
- Postgres remains the default provider and current behavior is preserved.
- Neo4j provider is implemented and selectable with `CHECKPOINTER_PROVIDER=neo4j`.
- `Neo4jConfig` is wired into runtime configuration.
- Startup/shutdown hooks initialize and tear down Neo4j provider state.
- `/health` and `/info` expose checkpointer status with granular `store` + `checkpointer` fields.
- Both providers are registered and available through the same runtime entry point.
- **Startup fail-fast**: when `CHECKPOINTER_PROVIDER=neo4j` is set but Neo4j init fails, the server raises `RuntimeError` at startup instead of silently degrading.
- **Degradation warning**: `neo4j_checkpointer()` logs a `WARNING` when it yields `None` while being the active provider.
- **Mixed-deployment `/health`**: the health endpoint now distinguishes `store` (always Postgres or in-memory) from `checkpointer` (pluggable), with a composite `persistence` label for backward compat (e.g. `"postgres+neo4j"`).
- **`/info` improvements**: `capabilities` section includes `store_backend` and `checkpointer` separately.
- **Operator documentation**: `docs/CHECKPOINTER_PROVIDERS.md` covers provider switching, env vars, mixed deployments, Docker Compose example, custom provider guide, caveats.
- Test coverage for this goal: **80 new tests** across Task-01 + Task-03 + Task-04, **1129 total passing**, zero regressions.

### What is intentionally not done yet
- No Neo4j-backed store equivalent was added. Store remains Postgres-only / existing runtime storage path.
- No live end-to-end validation against a real Neo4j instance has been performed yet — all Neo4j tests are mocked. This is the only remaining gap before full production sign-off.
- No automated data migration tool exists for moving checkpoint data between Postgres and Neo4j backends.

## Future Work

### Task-04: Validation, Docs & Startup Hardening — ✅ Complete

Completed items:
1. ✅ **Release documentation** — `docs/CHECKPOINTER_PROVIDERS.md` created with full operator guide (env vars, Docker Compose, mixed deployments, custom provider guide, caveats)
2. ✅ **Startup fail-fast hardening** — `app.on_startup()` raises `RuntimeError` when `CHECKPOINTER_PROVIDER=neo4j` but init fails; `neo4j_checkpointer()` logs `WARNING` on degradation
3. ✅ **`/health` mixed-deployment semantics** — separate `store`, `checkpointer`, and composite `persistence` fields
4. ✅ **`/info` improvements** — `capabilities.store_backend` and `capabilities.checkpointer` fields added
5. ✅ **Tests** — 10 new tests covering fail-fast, health semantics (4 backend combos), degradation warning log

Remaining (optional follow-up, not blocking release):
1. **Live Neo4j integration validation** — run against a real Neo4j instance to verify thread persistence, interrupt/resume, `/health` + `/info` responses
2. **Optional no-op provider** for intentionally stateless deployments
3. **Optional provider-specific health probe** endpoint details
4. **Optional provider startup metrics / telemetry**
5. **Optional store abstraction** if additional store backends are needed

## Known Tradeoffs / Risks

- The runtime now supports mixed persistence backends, but only for the checkpointer layer. This is correct, but it may confuse future operators unless documented clearly.
- Unknown provider names fail fast at resolution time, not necessarily during initial process boot if no request path touches the checkpointer yet.
- Neo4j initialization is present, but broad production-readiness depends on real environment validation, not just mocked tests.
- The eager provider registration pattern is practical and currently correct, but any future refactor touching module import order should be reviewed carefully.

## Handoff for Next Session

### Current state
Goal 49 is **feature-complete**:
- Task-01 ✅ — Provider abstraction
- Task-02 ✅ — Absorbed into Task-01 + Task-03
- Task-03 ✅ — Neo4j provider
- Task-04 ✅ — Docs, startup hardening, health semantics, tests

### Remaining optional work
- **Live Neo4j validation**: spin up Neo4j (Docker), set env vars, verify thread persistence across restarts, verify `/health` and `/info` responses. This is the only gap before full production sign-off.
- Decide whether to ship Neo4j provider as **stable** or **experimental/alpha** in release notes.

### Key files
- Provider abstraction: `server/checkpointer_provider.py`
- Neo4j provider: `server/neo4j_checkpointer.py`
- Config: `server/config.py` (`Neo4jConfig`)
- Startup/health/info: `server/app.py`
- Operator docs: `docs/CHECKPOINTER_PROVIDERS.md`
- Tests: `server/tests/test_checkpointer_provider.py`, `server/tests/test_neo4j_checkpointer.py`

### Important implementation facts to remember
- Provider switch is controlled by `CHECKPOINTER_PROVIDER` env var
- Default remains `postgres`
- Startup fails fast when `CHECKPOINTER_PROVIDER=neo4j` but init fails
- `/health` returns granular `store` + `checkpointer` + composite `persistence` fields
- Store abstraction was deliberately left out of this goal

## References

- Related existing persistence work: `Goal 12: Postgres Persistence`
- Runtime persistence entry point: `apps/python/src/server/database.py`
- Runtime graph execution path: `apps/python/src/server/agent.py`
- Graph injection boundary: `apps/python/src/graphs/registry.py`
- **Neo4j provider module**: `apps/python/src/server/neo4j_checkpointer.py`
- **Provider abstraction module**: `apps/python/src/server/checkpointer_provider.py`
- **Operator documentation**: `docs/CHECKPOINTER_PROVIDERS.md`
- **Neo4j checkpointer PyPI**: https://pypi.org/project/langgraph-checkpoint-neo4j/
- **Neo4j checkpointer repo**: https://github.com/l4b4r4b4b4/langgraph-checkpoint-neo4j
- **Neo4j checkpointer source (async)**: `packages/python/src/langgraph/checkpoint/neo4j/aio.py`
- **Neo4j checkpointer source (sync)**: `packages/python/src/langgraph/checkpoint/neo4j/__init__.py`
- **Neo4j checkpointer source (base/Cypher)**: `packages/python/src/langgraph/checkpoint/neo4j/base.py`
- **Neo4j dev docker-compose**: `docker-compose.yml` in checkpointer repo (Neo4j 5 Community, bolt://localhost:7387)
