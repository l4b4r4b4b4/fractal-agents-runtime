# Goal 50: vNext — Neo4j-Native Runtime Store + TS/Bun-Only Runtime

| Field        | Value                                               |
|--------------|-----------------------------------------------------|
| **Goal ID**  | 50                                                  |
| **Title**    | vNext — Neo4j-Native Runtime Store + TS/Bun-Only Runtime |
| **Priority** | P0 — Strategic / Platform Architecture              |
| **Status**   | 🟡 Planning                                         |
| **Created**  | 2026-03-26                                           |
| **Parent**   | None (new architecture boundary)                    |
| **Depends**  | Goal 49 ✅ (checkpointer provider abstraction)      |
|              | Goal 29 ⚪ (dynamic graph loading research)          |
|              | Goal 27 ✅ (TS runtime v0.1.0 feature parity)       |
|              | Goal 33 🟡 (TS Postgres native performance)         |

---

## Overview

Clean-slate architecture cut for the Fractal Agents Runtime:

1. **Neo4j becomes the primary runtime datastore** — all runtime entities
   (assistants, threads, runs, messages, checkpoints, tool calls, store KV)
   move to Neo4j where relationship traversal and lineage queries are the
   dominant access patterns.

2. **TS/Bun becomes the only runtime target** — Python/Robyn is retired as
   a runtime. Python remains only as specialized MCP tool microservices
   when hard dependencies exist (e.g., specific ML libraries).

3. **Supabase is scoped to auth + files only** — user identity, JWT
   verification, RBAC policies, and object/file storage stay in Supabase.
   No runtime entity data in Supabase Postgres.

4. **Dynamic graph loading** — new LangGraph definitions can be onboarded
   at runtime without image rebuilds, leveraging Bun's native TS execution
   and `import()` capabilities.

**No production deployments or data exist.** There is no backward
compatibility requirement. This is a clean cut.

---

## Success Criteria

1. All runtime entities stored in Neo4j with a graph-native schema
   (labels, relationships, indexes — not relational tables mapped to nodes).
2. TS/Bun runtime serves all API endpoints currently served by Python/Robyn.
3. Supabase handles only: auth (JWT issue/verify), RBAC, file/object storage.
4. New graph definitions can be loaded without Docker image rebuild.
5. `/health` and `/info` reflect Neo4j as the runtime store.
6. All existing TS test suites pass against Neo4j backend.
7. Python runtime can be removed from the Docker Compose / deployment manifests
   without breaking any user-facing functionality.

---

## Context & Current State

### What exists today (as of Goal 49 completion)

#### Python Runtime (Robyn) — `apps/python/`
- Full LangGraph-compatible API (34 paths, 44 operations)
- Postgres persistence (checkpointer + store + app CRUD)
- Neo4j checkpointer provider (Goal 49 — just shipped)
- 1945+ tests passing
- Supabase JWT auth
- Langfuse tracing, MCP tools, A2A protocol, crons

#### TypeScript Runtime (Bun) — `apps/ts/`
- Full feature parity with Python (v0.1.0, Goal 27 ✅)
- 1923 tests, 3648 assertions
- Postgres persistence via native `Bun.sql` driver
- Custom `BunPoolAdapter` for LangGraph checkpoint-postgres
- Graph registry with lazy loading + SHA-256 keyed graph cache (5min TTL)
- Supabase JWT auth, Langfuse tracing, A2A, crons, metrics
- **No Neo4j integration** — zero references

#### Neo4j (Goal 49)
- `langgraph-checkpoint-neo4j` v0.0.0 (Python, published on PyPI)
- Validated against Neo4j 2026 Community Edition
- Provider abstraction pattern: `@register_checkpointer_provider("neo4j")`
- Per-request lifecycle, startup probe, idempotent schema setup
- 19 integration tests passing against live Neo4j 2026
- **No TS/JS equivalent** of the Neo4j checkpointer package exists yet

#### Dynamic Graph Loading (Goal 29)
- Research complete, implementation not started
- Bun primitives identified: `Bun.build()`, `Bun.Transpiler`, Plugin API
- Phased approach designed (file discovery → API upload → worker isolation)
- Security model: import allowlist via `scanImports()`

#### Supabase
- Currently handles: auth, user identity, JWT, RBAC
- Also currently used for: Postgres database (runtime entities)
- File/object storage available but not heavily used by runtime

### Key architectural facts

- Both runtimes share the same Postgres schema (by design, Goal 25)
- TS runtime uses `Bun.sql` (native C/Zig driver) — faster than node-postgres
- Graph cache eliminates per-request graph compilation
- Bun is single-threaded → simpler auth passing (no ContextVar needed)
- TS graph registry already supports `registerGraphLazy()` with dynamic `import()`

---

## Architecture Decision: What Goes Where

### Neo4j (primary runtime store)

Move these entities — they have **relationship-heavy access patterns**:

| Entity | Why Neo4j | Current Location |
|--------|-----------|-----------------|
| `Assistant` (+ versions) | Config lineage, tool relationships, graph_id refs | Postgres |
| `Thread` | Run chains, message sequences, checkpoint refs | Postgres |
| `Run` | Causal chains (parent → child), status transitions | Postgres |
| `Message` (human/ai/tool) | Conversation graph, tool-call edges | Postgres (state snapshots) |
| `Checkpoint` | Graph state snapshots, checkpoint parent chains | Postgres (+ Neo4j via Goal 49) |
| `CheckpointWrite` | Pending channel writes per checkpoint | Postgres |
| `ToolCall` / `ToolResult` | Call → result edges, capability graphs | Embedded in messages |
| `Store` (KV namespaces) | Cross-thread memory, namespace hierarchy | Postgres |
| `Cron` (scheduled runs) | Links to assistant + thread, schedule metadata | Postgres |
| `MCPServer` / `ToolCapability` | Capability graph, assistant-uses-tool edges | Config JSON blobs |
| `GraphDefinition` / `GraphVersion` | Version lineage, activation per tenant | Code (registry) |
| `PromptTemplate` (+ versions) | Version chains, usage tracking | Langfuse (external) |

### Supabase (auth + files only)

Keep these — they are **identity/security/binary primitives**:

| Entity | Why Supabase | Notes |
|--------|-------------|-------|
| `User` / identity | JWT issue/verify, OAuth providers | Source of truth for "who" |
| RBAC policies | Row-level security, permission rules | Policy enforcement |
| File/object storage | Binary artifacts, uploads, logs | Blob storage |
| Audit log (optional) | SQL BI compatibility for compliance | Mirror/event sink |

### Explicitly NOT in Neo4j

| Data | Why Not | Where |
|------|---------|-------|
| User credentials / passwords | Security boundary | Supabase Auth |
| Large binary blobs | Neo4j is not a blob store | Supabase Storage |
| SQL reporting / BI queries | Relational is better for flat aggregation | Optional Postgres mirror |

### Decision Rule

> Move to Neo4j when queries are predominantly **multi-hop, lineage,
> causality, capability matching, or topology-aware**.
>
> Keep outside Neo4j when data is primarily **identity/security,
> large binary payloads, or strict tabular reporting**.

---

## Neo4j Schema Design (Draft)

### Node Labels

```cypher
(:Assistant {id, name, graph_id, config, created_at, updated_at, owner_id})
(:Thread {id, status, metadata, created_at, updated_at, owner_id})
(:Run {id, status, metadata, created_at, updated_at, owner_id})
(:Message {id, type, content, created_at})  // type: human|ai|tool|system
(:Checkpoint {id, thread_id, checkpoint_ns, channel_values, created_at})
(:ToolCall {id, name, args, created_at})
(:ToolResult {id, content, created_at})
(:StoreNamespace {namespace, key, value, created_at, updated_at, owner_id})
(:CronJob {id, schedule, payload, enabled, created_at, owner_id})
(:GraphDefinition {id, name, version, source_hash, created_at})
(:MCPServer {name, url, transport})
(:ToolCapability {name, description, schema})
```

### Relationships

```cypher
(:Assistant)-[:USES_GRAPH]->(:GraphDefinition)
(:Assistant)-[:CONNECTS_TO]->(:MCPServer)
(:MCPServer)-[:PROVIDES]->(:ToolCapability)
(:Assistant)-[:HAS_TOOL]->(:ToolCapability)

(:Thread)-[:BELONGS_TO]->(:Assistant)
(:Run)-[:IN_THREAD]->(:Thread)
(:Run)-[:USES_ASSISTANT]->(:Assistant)
(:Run)-[:PARENT_RUN]->(:Run)

(:Message)-[:IN_THREAD]->(:Thread)
(:Message)-[:IN_RUN]->(:Run)
(:Message)-[:NEXT]->(:Message)  // conversation sequence
(:Message)-[:TRIGGERED]->(:ToolCall)
(:ToolCall)-[:PRODUCED]->(:ToolResult)
(:ToolResult)-[:RESPONSE_TO]->(:ToolCall)

(:Checkpoint)-[:FOR_THREAD]->(:Thread)
(:Checkpoint)-[:PARENT]->(:Checkpoint)

(:CronJob)-[:TARGETS]->(:Assistant)
(:CronJob)-[:IN_THREAD]->(:Thread)

(:GraphDefinition)-[:PREVIOUS_VERSION]->(:GraphDefinition)
```

### Indexes

```cypher
CREATE INDEX assistant_id FOR (a:Assistant) ON (a.id)
CREATE INDEX assistant_owner FOR (a:Assistant) ON (a.owner_id)
CREATE INDEX thread_id FOR (t:Thread) ON (t.id)
CREATE INDEX thread_owner FOR (t:Thread) ON (t.owner_id)
CREATE INDEX run_id FOR (r:Run) ON (r.id)
CREATE INDEX checkpoint_thread FOR (c:Checkpoint) ON (c.thread_id)
CREATE INDEX store_ns_key FOR (s:StoreNamespace) ON (s.namespace, s.key)
CREATE INDEX message_thread FOR (m:Message) ON (m.thread_id)
```

### Constraints

```cypher
CREATE CONSTRAINT assistant_unique_id FOR (a:Assistant) REQUIRE a.id IS UNIQUE
CREATE CONSTRAINT thread_unique_id FOR (t:Thread) REQUIRE t.id IS UNIQUE
CREATE CONSTRAINT run_unique_id FOR (r:Run) REQUIRE r.id IS UNIQUE
CREATE CONSTRAINT checkpoint_unique_id FOR (c:Checkpoint) REQUIRE c.id IS UNIQUE
```

---

## TS/Bun Runtime — Migration Scope

### What the TS runtime already has (keep/extend)

| Component | Status | Action |
|-----------|--------|--------|
| Graph registry (`registerGraph`, `registerGraphLazy`) | ✅ Complete | Extend for dynamic loading |
| Graph cache (SHA-256 keyed, 5min TTL) | ✅ Complete | Keep as-is |
| `Bun.serve()` HTTP server | ✅ Complete | Keep |
| SSE streaming | ✅ Complete | Keep |
| Supabase JWT auth | ✅ Complete | Keep (auth-only) |
| Langfuse tracing | ✅ Complete | Keep |
| A2A protocol | ✅ Complete | Keep |
| Crons (APScheduler equivalent) | ✅ Complete | Keep |
| All route handlers | ✅ Complete | Rewire to Neo4j storage |
| `InMemoryStorage` | ✅ Complete | Keep for dev/testing fallback |
| `PostgresStorage` | ✅ Complete | Replace with `Neo4jStorage` |
| `BunPoolAdapter` (Postgres checkpointer) | ✅ Complete | Replace with Neo4j checkpointer |

### What needs to be built

| Component | Priority | Description |
|-----------|----------|-------------|
| `Neo4jStorage` | P0 | Implements `Storage` interface against Neo4j |
| Neo4j checkpointer (TS) | P0 | `@langchain/langgraph-checkpoint-neo4j` or custom |
| Neo4j driver integration | P0 | `neo4j-driver` npm package for Bun |
| Schema setup / migrations | P0 | Idempotent Cypher setup (like Python `setup()`) |
| Dynamic graph loader | P1 | File-based discovery → API upload (Goal 29 phases) |
| Graph bundle verification | P2 | Signed bundles, import allowlist |
| Worker isolation | P3 | Untrusted graph code sandboxing |

### What gets removed

| Component | Action |
|-----------|--------|
| `PostgresStorage` class | Remove (replaced by `Neo4jStorage`) |
| `BunPoolAdapter` | Remove (no more Postgres checkpointer) |
| `@langchain/langgraph-checkpoint-postgres` dep | Remove |
| `Bun.sql` usage for runtime entities | Remove (keep only if Supabase needs direct queries) |
| Python runtime (`apps/python/`) | Archive / remove from active deployment |
| Python Dockerfile | Remove from CI/CD |
| `robyn-server` / `python-runtime` compose service | Remove |

---

## Dynamic Graph Loading (from Goal 29 research)

### Phase 1 — File-based discovery (low risk, do first)
- `GRAPH_DIR` env var points to a directory of `.ts` files
- On startup, scan directory, `import()` each file
- Each file exports a graph factory conforming to `GraphFactory` type
- Auto-register via `registerGraph()`
- **Restart required** to pick up new graphs

### Phase 2 — API-driven upload + compilation
- `POST /graphs` endpoint accepts TS source
- `Bun.build()` compiles to executable module
- Register into graph registry
- **No restart required** — hot registration

### Phase 3 — Multi-file bundles + worker isolation
- Upload ZIP/tar bundles with multiple files
- `Bun.Transpiler.scanImports()` for allowlist enforcement
- Optional worker thread isolation for untrusted code

### Phase 4 — DB-backed graph store
- Graph source/bundles stored in Neo4j (or object storage)
- Load on demand, cache compiled output
- Version activation per tenant/assistant

### Security Model
- Import allowlist: only `@langchain/*`, `@langfuse/*`, `zod`, `langchain` allowed
- Trusted-user-only access initially (admin role)
- Signed bundle verification in Phase 3+
- No `eval()` — always `Bun.build()` or dynamic `import()`

---

## Risks & Mitigations

| Risk | Severity | Mitigation |
|------|----------|------------|
| No `@langchain/langgraph-checkpoint-neo4j` TS package exists | High | Build it (port Python implementation, or write custom TS saver) |
| Neo4j driver compatibility with Bun | Medium | `neo4j-driver` npm package should work; test early |
| Authorization split-brain (Neo4j vs Supabase) | Medium | Pass `owner_id` from Supabase JWT into all Neo4j queries; never store auth in Neo4j |
| Neo4j operational complexity | Medium | Docker Compose for dev; managed Neo4j Aura for prod |
| Dynamic graph loading security | Medium | Import allowlist + admin-only + signed bundles |
| Loss of SQL BI/reporting | Low | Optional event mirror to Postgres/BigQuery if needed |
| Performance regression from Postgres→Neo4j | Low | Benchmark early; Neo4j excels at the access patterns we have |

---

## Constraints

1. **No backward compatibility required** — no prod data, no migrations.
2. **Auth stays in Supabase** — Neo4j never stores credentials or JWTs.
3. **Single runtime target** — TS/Bun only. No Python feature parity.
4. **MCP tools can be Python** — specialized capabilities behind MCP protocol.
5. **Neo4j Community Edition** — no enterprise-only features relied upon.

---

## Task Breakdown

### Epic 1: Neo4j Runtime Store (TS)

| Task | Description | Depends | Priority |
|------|-------------|---------|----------|
| T-01 ✅ | Add `neo4j-driver` to TS runtime, verify Bun compat | — | P0 |
| T-02 | Design + implement Neo4j schema setup (Cypher migrations) | T-01 | P0 |
| T-03 | Implement `Neo4jStorage` (AssistantStore interface) | T-02 | P0 |
| T-04 | Implement `Neo4jStorage` (ThreadStore + state history) | T-02 | P0 |
| T-05 | Implement `Neo4jStorage` (RunStore) | T-02 | P0 |
| T-06 | Implement `Neo4jStorage` (StoreStorage — KV namespaces) | T-02 | P0 |
| T-07 | Implement `Neo4jStorage` (CronStore) | T-02 | P1 |
| T-08 ✅ | Build TS Neo4j checkpointer (`BaseCheckpointSaver` impl) | T-01 | P0 |
| T-09 | Wire `Neo4jStorage` into all route handlers | T-03..T-07 | P0 |
| T-10 | Update `/health` and `/info` for Neo4j backend | T-09 | P0 |
| T-11 | Port all existing storage tests to Neo4j backend | T-09 | P0 |
| T-12 | Integration tests against live Neo4j 2026 | T-11 | P0 |

### Epic 2: Remove Postgres Runtime Dependency

| Task | Description | Depends | Priority |
|------|-------------|---------|----------|
| T-13 | Remove `PostgresStorage` class | T-09 | P1 |
| T-14 | Remove `BunPoolAdapter` and checkpoint-postgres dep | T-08 | P1 |
| T-15 | Remove `Bun.sql` usage for runtime entities | T-13 | P1 |
| T-16 | Update Docker Compose (remove Postgres for runtime) | T-15 | P1 |
| T-17 | Update docs / env var documentation | T-16 | P1 |

### Epic 3: Python Runtime Retirement

| Task | Description | Depends | Priority |
|------|-------------|---------|----------|
| T-18 | Archive `apps/python/` (move to `archive/` or separate repo) | T-12 | P1 |
| T-19 | Remove Python Dockerfile from CI/CD | T-18 | P1 |
| T-20 | Remove Python compose services | T-18 | P1 |
| T-21 | Update README and top-level docs | T-20 | P1 |

### Epic 4: Dynamic Graph Loading

| Task | Description | Depends | Priority |
|------|-------------|---------|----------|
| T-22 | Implement `GRAPH_DIR` file-based discovery (Phase 1) | T-09 | P1 |
| T-23 | Add `POST /graphs` upload + compile endpoint (Phase 2) | T-22 | P2 |
| T-24 | Import allowlist enforcement via `scanImports()` | T-23 | P2 |
| T-25 | Bundle upload + worker isolation (Phase 3) | T-24 | P3 |
| T-26 | Neo4j-backed graph source store (Phase 4) | T-25 | P3 |

### Epic 5: Supabase Scoping

| Task | Description | Depends | Priority |
|------|-------------|---------|----------|
| T-27 | Audit all Supabase usage — confirm auth + files only | T-13 | P1 |
| T-28 | Remove any runtime entity queries against Supabase Postgres | T-27 | P1 |
| T-29 | Document Supabase-only responsibilities in arch docs | T-28 | P1 |

---

## Execution Order (Recommended)

### Phase A — Foundation (Epics 1 partial)
> **Goal: Neo4j storage working in TS runtime, tests passing**

1. T-01: neo4j-driver + Bun compat
2. T-02: Schema setup
3. T-08: TS Neo4j checkpointer
4. T-03 + T-04 + T-05 + T-06: Neo4jStorage (core stores)
5. T-09: Wire into routes
6. T-10: Health/info
7. T-11 + T-12: Tests

### Phase B — Cleanup (Epics 2, 3, 5)
> **Goal: Single-runtime, single-store, clean architecture**

8. T-13..T-17: Remove Postgres runtime dependency
9. T-27..T-29: Scope Supabase
10. T-18..T-21: Archive Python runtime

### Phase C — Dynamic Loading (Epic 4)
> **Goal: Runtime graph onboarding without rebuild**

11. T-22: File-based discovery
12. T-23..T-26: API upload, bundles, isolation

---

## Open Questions

1. **TS Neo4j checkpointer**: Port from Python `langgraph-checkpoint-neo4j`,
   or write a new TS-native implementation from scratch? The Python one is
   our own repo — we know the Cypher queries and schema.

2. **neo4j-driver Bun compatibility**: The `neo4j-driver` npm package uses
   `net` and `tls` from Node.js. Bun supports these, but edge cases may
   exist. Needs early validation (T-01).

3. **Store KV in Neo4j**: The `StoreStorage` (cross-thread memory) is
   currently flat key-value. Is a graph-native model (namespace nodes +
   relationships) worth the overhead, or should we keep it simple
   (single node label with namespace+key compound index)?

4. **Langfuse prompt storage**: Currently prompts live in Langfuse (external).
   Should prompt templates/versions also live in Neo4j for lineage queries?
   Or keep Langfuse as source-of-truth for prompts?

5. **Multi-tenancy in Neo4j**: Owner isolation via `owner_id` property
   filtering on every query, or separate Neo4j databases per tenant?
   Property filtering is simpler; separate DBs is more secure.

6. **Keeping `InMemoryStorage` for dev?**: Should the TS runtime still
   support `InMemoryStorage` as a fallback when `NEO4J_URI` is unset?
   Useful for quick local dev and CI tests.

---

## Related Goals

| Goal | Relation |
|------|----------|
| Goal 49 ✅ | Checkpointer provider abstraction — pattern reusable in TS |
| Goal 29 ⚪ | Dynamic graph loading research — feeds Epic 4 |
| Goal 27 ✅ | TS runtime v0.1.0 feature parity — baseline for vNext |
| Goal 33 🟡 | TS Postgres native performance — `BunPoolAdapter` work informative |
| Goal 25 ✅ | TS auth + persistence — storage interface to implement against Neo4j |
| Goal 03 ✅ | TS runtime v0.0.1 — original graph registry design |
| Goal 12 ✅ | Postgres persistence — schema we're replacing |

---

## References

- Neo4j 2026 Community: https://neo4j.com/deployment-center/
- Neo4j JS Driver: https://www.npmjs.com/package/neo4j-driver
- LangGraph.js Checkpointer base: `@langchain/langgraph-checkpoint`
- Python Neo4j checkpointer (our repo): https://github.com/l4b4r4b4b4/langgraph-checkpoint-neo4j
- Bun dynamic import: https://bun.sh/docs/runtime/modules
- Bun.build API: https://bun.sh/docs/bundler
- Bun.Transpiler: https://bun.sh/docs/api/transpiler
- TS runtime graph registry: `apps/ts/src/graphs/registry.ts`
- TS runtime storage interface: `apps/ts/src/storage/types.ts`
- TS runtime graph cache: `apps/ts/src/graphs/graph-cache.ts`
- Operator docs (checkpointer providers): `docs/CHECKPOINTER_PROVIDERS.md`

---

## Handoff for Next Session

### Starting point
This goal is in **planning** status. All research is done. Implementation
has not started.

### Best first move
**T-01: Add `neo4j-driver` to TS runtime and verify Bun compatibility.**

```bash
cd apps/ts && bun add neo4j-driver
```

Then write a minimal test that connects to a local Neo4j instance
(use the `neo4j` service from `docker-compose.yml`) and runs a
`RETURN 1 AS n` Cypher query. If this works, the entire architecture
is viable.

### Key files to read first
- `apps/ts/src/storage/types.ts` — the `Storage` interface to implement
- `apps/ts/src/storage/postgres.ts` — reference implementation to port
- `apps/ts/src/graphs/registry.ts` — graph registry to extend
- `apps/ts/src/graphs/graph-cache.ts` — graph cache (keep as-is)
- `apps/python/src/server/neo4j_checkpointer.py` — Python Neo4j provider to port
- `docker-compose.yml` — Neo4j service already defined (port 7688)

### Environment setup
```bash
# Start Neo4j
docker compose up -d neo4j

# Verify connectivity
curl http://localhost:7475  # Browser UI

# TS runtime with Neo4j
cd apps/ts
NEO4J_URI=bolt://localhost:7688 NEO4J_USERNAME=neo4j NEO4J_PASSWORD=password bun run dev
```

### Important facts
- **No backward compat needed** — no prod data, clean slate
- **Python runtime can be archived** — all capabilities exist in TS
- **Auth stays in Supabase** — Neo4j never stores credentials
- **MCP tools can still be Python** — behind protocol boundary
- **Neo4j 2026 Community** is the target (already in docker-compose.yml)
- **`InMemoryStorage` should stay** for dev/CI fallback
- **Graph registry already supports lazy loading** via `registerGraphLazy()`

---

## Completed Work Log

### 2026-04-06 — T-01 + T-08 Validated (External Package)

- **T-01 (neo4j-driver Bun compat):** ✅ Validated. `@luke_skywalker88/langgraph-checkpoint-neo4j` uses `neo4j-driver@^5.28.0` and passes 714 upstream validation tests + 6 Bun smoke tests. Added `neo4j-driver@^5.28.0` as direct dependency to `apps/ts/package.json`.
- **T-08 (TS Neo4j checkpointer):** ✅ Complete. Published as `@luke_skywalker88/langgraph-checkpoint-neo4j@0.0.1` on npm. Full `BaseCheckpointSaver<number>` implementation with `Neo4jSaver.fromConnString()`, idempotent `setup()`, per-request `close()` lifecycle. Added as dependency to `apps/ts/package.json`.
