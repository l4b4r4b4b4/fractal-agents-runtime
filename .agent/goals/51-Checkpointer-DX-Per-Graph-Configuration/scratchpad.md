# Goal 51: Checkpointer DX — Runtime-Level + Per-Graph Configuration

| Field        | Value                                                    |
|--------------|----------------------------------------------------------|
| **Goal ID**  | 51                                                       |
| **Title**    | Checkpointer DX — Runtime & Per-Graph Config + Injection |
| **Priority** | P0 — Developer Experience / Core Infrastructure         |
| **Status**   | 🟡 In Progress                                           |
| **Created**  | 2026-03-26                                                |
| **Parent**   | Goal 50 (vNext Neo4j-Native TS Runtime)                  |
| **Depends**  | Goal 49 ✅ (checkpointer provider abstraction — Python)  |
|              | Goal 50 🟡 (vNext architecture — Neo4j + TS/Bun)        |
|              | Goal 27 ✅ (TS runtime v0.1.0 feature parity)            |

---

## Overview

Provide convenient, declarative configuration for LangGraph checkpointers at
two levels:

1. **Runtime-level** — a default checkpointer for the entire server instance,
   selected via environment variables or startup config.
2. **Per-graph level** — individual LangGraph definitions can declare or
   override their checkpointer variant (e.g., a stateless graph uses
   `"memory"`, a long-running research graph uses `"neo4j"` with a dedicated
   database).

The configured checkpointer is **automatically injected** into the correct
places following LangGraph best practices — the graph author never manually
threads a checkpointer through compilation and invocation.

### Why this matters

Today, checkpointer wiring is scattered:
- The route handler creates the checkpointer context manager.
- It passes it to the graph factory as `options.checkpointer`.
- The graph factory passes it to `graph.compile({ checkpointer })`.
- If someone forgets a step, the graph silently runs stateless.

This goal makes the happy path zero-boilerplate and the override path
one-liner declarative.

---

## Success Criteria

1. A graph author can write a graph factory that receives a checkpointer
   without knowing *which* backend it comes from.
2. A graph author can override the runtime default with a single declaration
   (decorator, config object, or registration option).
3. The runtime injects the correct checkpointer into `graph.compile()`
   automatically — no manual plumbing in route handlers.
4. Misconfiguration (e.g., requesting `"neo4j"` when Neo4j is not connected)
   fails fast with a clear error, not silent stateless degradation.
5. The system works for both built-in and dynamically loaded graphs.
6. Existing graphs that don't declare a checkpointer preference get the
   runtime default (backward compatible).

---

## Design

### Level 1 — Runtime Default

The runtime declares a default checkpointer backend via environment:

```bash
# Environment-based (operator concern)
CHECKPOINTER_PROVIDER=neo4j
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=password
```

At startup, the runtime:
1. Reads `CHECKPOINTER_PROVIDER` (default: `"neo4j"` in vNext, was `"postgres"`).
2. Validates connectivity (fail-fast if unreachable).
3. Stores the resolved provider as the runtime default.
4. Every graph that doesn't declare an override uses this default.

### Level 2 — Per-Graph Override

A graph definition can declare its checkpointer preference. Three
ergonomic options (implement at least one, ideally all three):

#### Option A — Registration-time config (TS)

```ts
// In graph registry — declarative at registration
registerGraph("stateless-tool", myFactory, {
  checkpointer: "memory",   // override: always in-memory
});

registerGraph("research-agent", researchFactory, {
  checkpointer: "neo4j",    // explicit: use Neo4j even if runtime default changes
  checkpointerConfig: {
    database: "research",    // optional provider-specific config
  },
});

registerGraph("default-agent", agentFactory);
// no checkpointer option → uses runtime default
```

#### Option B — Factory-level decorator/wrapper (TS)

```ts
// Wraps a graph factory with checkpointer preference metadata
import { withCheckpointer } from "@/graphs/checkpointer";

export const graph = withCheckpointer("neo4j")(
  async (config, options) => {
    const model = createModel(config);
    const workflow = new StateGraph(AgentState)
      .addNode("model", callModel)
      .compile({
        checkpointer: options.checkpointer,  // auto-injected
      });
    return workflow;
  }
);
```

#### Option C — Graph definition object (TS)

```ts
// Single object export — framework handles wiring
import { defineGraph } from "@/graphs/define";

export default defineGraph({
  id: "research-agent",
  checkpointer: "neo4j",
  builder: async (config, { checkpointer, store }) => {
    // checkpointer is already the resolved Neo4j instance
    return workflow.compile({ checkpointer });
  },
});
```

#### Python equivalent (decorator — already partially exists from Goal 49)

```python
from server.checkpointer_provider import with_checkpointer

@with_checkpointer("neo4j")
async def graph(config, *, checkpointer=None, store=None):
    workflow = StateGraph(AgentState)
    # ...
    return workflow.compile(checkpointer=checkpointer)
```

### Injection Flow

```
Request arrives
    │
    ▼
Route handler (streams.ts / runs.ts)
    │
    ├─ resolveGraphFactory(graph_id)
    │      │
    │      ▼
    │  Registry returns factory + checkpointer preference
    │      │
    │      ▼
    ├─ resolveCheckpointer(preference || runtime_default)
    │      │
    │      ▼
    │  Creates per-request checkpointer instance
    │      │
    │      ▼
    └─ factory(config, { checkpointer, store })
           │
           ▼
       graph.compile({ checkpointer })  ← auto-injected
```

The route handler never names a specific backend. It calls a single
function that resolves the right checkpointer based on:

1. Per-graph override (if declared at registration).
2. Runtime default (if no override).
3. `"memory"` fallback (if nothing is configured — dev mode).

---

## Checkpointer Provider Registry (TS — port from Python Goal 49)

Port the Python provider abstraction to TS with the same semantics:

```ts
// checkpointer-provider.ts

type CheckpointerFactory = () => Promise<BaseCheckpointSaver | null>;

const providers = new Map<string, CheckpointerFactory>();
let defaultProvider = "neo4j";

export function registerCheckpointerProvider(
  name: string,
  factory: CheckpointerFactory,
  options?: { default?: boolean },
): void;

export function resolveCheckpointerProvider(
  name?: string,
): CheckpointerFactory;

export async function createCheckpointer(
  name?: string,
): Promise<BaseCheckpointSaver | null>;

export function getActiveProviderName(): string;
export function getRegisteredProviders(): string[];
```

Built-in providers:

| Provider   | Backend          | When to use                        |
|------------|------------------|------------------------------------|
| `"neo4j"`  | AsyncNeo4jSaver  | Production default (vNext)         |
| `"memory"` | MemorySaver      | Dev, testing, stateless graphs     |
| `"none"`   | yields `null`    | Explicitly stateless deployments   |

Note: `"postgres"` is intentionally dropped in vNext (Goal 50). If needed
later, it can be re-added as a provider without changing the abstraction.

---

## Extended Graph Registry

The existing `registerGraph()` and `registerGraphLazy()` signatures extend
to accept an optional checkpointer preference:

```ts
// Current signature
registerGraph(graphId: string, factory: GraphFactory): void;

// Extended signature
registerGraph(
  graphId: string,
  factory: GraphFactory,
  options?: GraphRegistrationOptions,
): void;

interface GraphRegistrationOptions {
  /**
   * Checkpointer provider name for this graph.
   * When set, overrides the runtime default.
   *
   * Special values:
   * - "memory" — always use MemorySaver (stateless)
   * - "none"   — no checkpointer (explicitly stateless)
   * - undefined — use runtime default
   */
  checkpointer?: string;

  /**
   * Provider-specific configuration (e.g., Neo4j database name).
   * Passed to the checkpointer factory.
   */
  checkpointerConfig?: Record<string, unknown>;
}
```

The registry stores the preference alongside the factory. When
`resolveGraphFactory()` is called, it returns both the factory and the
checkpointer preference so the route handler can resolve the right
checkpointer.

```ts
// New return type for resolveGraphFactory
interface ResolvedGraph {
  factory: GraphFactory;
  checkpointer?: string;          // per-graph override or undefined
  checkpointerConfig?: Record<string, unknown>;
}

export function resolveGraphFactory(graphId?: string | null): ResolvedGraph;
```

---

## GraphFactoryOptions — Injection Contract

The existing `GraphFactoryOptions` interface already has the right shape:

```ts
interface GraphFactoryOptions {
  checkpointer?: unknown;  // injected by runtime
  store?: unknown;         // injected by runtime
}
```

The graph author receives a ready-to-use checkpointer instance. They pass
it to `graph.compile({ checkpointer })`. They never create, configure, or
manage the checkpointer lifecycle.

---

## Lifecycle Management

### Per-request vs shared

| Provider   | Lifecycle                | Reason                              |
|------------|--------------------------|-------------------------------------|
| `"neo4j"`  | Per-request (new driver)  | Avoid event-loop binding, clean shutdown |
| `"memory"` | Shared singleton          | In-memory state must persist across requests |
| `"none"`   | No instance               | Yields `null`                       |

For `"neo4j"`, the per-request pattern mirrors the Python implementation:

```ts
// Each request creates and closes its own driver session
const saver = Neo4jSaver.fromConnString(uri, { auth });
try {
  const compiled = graph.compile({ checkpointer: saver });
  const result = await compiled.invoke(input, config);
} finally {
  await saver.close();
}
```

For `"memory"`, a single `MemorySaver` instance is shared across requests
(otherwise each request starts with empty state):

```ts
// Module-level singleton
const memorySaver = new MemorySaver();

registerCheckpointerProvider("memory", async () => memorySaver);
```

---

## Fail-Fast Behavior

| Scenario | Behavior |
|----------|----------|
| `CHECKPOINTER_PROVIDER=neo4j` but Neo4j unreachable at startup | `RuntimeError` / `process.exit(1)` — refuse to start |
| Per-graph `checkpointer: "neo4j"` but Neo4j not initialized | Throw at request time with clear error naming the graph |
| Per-graph `checkpointer: "unknown_provider"` | Throw at registration time — fail before any request |
| No `CHECKPOINTER_PROVIDER` set, no Neo4j config | Fall back to `"memory"` with startup warning |

---

## Task Breakdown

| Task | Description | Priority | Depends |
|------|-------------|----------|---------|
| **T-01** ✅ | Port checkpointer provider registry to TS (`checkpointer-provider.ts`) | P0 | Goal 50 T-01 |
| **T-02** ✅ | Implement `"memory"` provider (MemorySaver singleton) | P0 | T-01 |
| **T-03** ✅ | Implement `"neo4j"` provider (per-request Neo4jSaver) | P0 | Goal 50 T-08 |
| **T-04** ✅ | Implement `"none"` provider (explicit null) | P0 | T-01 |
| T-05 | Extend `registerGraph()` / `registerGraphLazy()` with `GraphRegistrationOptions` | P0 | T-01 |
| T-06 | Update `resolveGraphFactory()` to return `ResolvedGraph` | P0 | T-05 |
| T-07 | Build `resolveCheckpointerForGraph()` — merges per-graph + runtime default | P0 | T-06, T-01 |
| T-08 | Update route handlers (streams, runs, agent) to use injection flow | P0 | T-07 |
| T-09 | Implement `withCheckpointer()` wrapper (Option B) | P1 | T-01 |
| T-10 | Implement `defineGraph()` builder (Option C) | P1 | T-01 |
| T-11 | Startup fail-fast validation | P0 | T-03 |
| **T-12** ✅ | Tests — provider registry unit tests | P0 | T-01..T-04 |
| T-13 | Tests — per-graph override resolution | P0 | T-05..T-07 |
| T-14 | Tests — injection flow integration tests | P0 | T-08 |
| T-15 | Tests — fail-fast scenarios | P0 | T-11 |
| T-16 | Update `/health` and `/info` to show per-graph checkpointer info | P1 | T-08 |
| T-17 | Documentation — graph author guide (how to declare checkpointer preference) | P1 | T-08 |

---

## Interaction with Goal 50

This goal **layers on top of** Goal 50's Neo4j runtime store:

- Goal 50 builds the `Neo4jSaver` TS implementation and `Neo4jStorage`.
- Goal 51 wraps that implementation in a provider registry and adds the
  per-graph configuration + injection DX.

Execution order:

1. Goal 50 T-01 (neo4j-driver Bun compat) — **must come first**
2. Goal 51 T-01..T-04 (provider registry + memory/none providers) — **can start immediately after T-01**
3. Goal 50 T-08 (TS Neo4j checkpointer) — **parallel with Goal 51 T-01..T-04**
4. Goal 51 T-03 (wire Neo4j provider) — **after Goal 50 T-08**
5. Goal 51 T-05..T-08 (per-graph config + injection) — **after T-03**

The two goals can be worked on in parallel with this dependency chain.

---

## Interaction with Goal 29 (Dynamic Graph Loading)

When a graph is loaded dynamically (Goal 29 — file discovery or API upload),
it can declare its checkpointer preference in the same way:

```ts
// Dynamically loaded graph file: graphs/custom-agent.ts
import { defineGraph } from "@/graphs/define";

export default defineGraph({
  id: "custom-agent",
  checkpointer: "memory",  // this graph is stateless
  builder: async (config, { checkpointer }) => {
    // checkpointer is MemorySaver, regardless of runtime default
    return workflow.compile({ checkpointer });
  },
});
```

The dynamic loader reads the `checkpointer` field from the exported
definition and passes it to `registerGraph()` with the appropriate
`GraphRegistrationOptions`.

---

## Examples — Complete DX Scenarios

### Scenario 1: Operator sets runtime default, graph author does nothing

```bash
# Operator sets once in deployment config
CHECKPOINTER_PROVIDER=neo4j
NEO4J_URI=bolt://neo4j:7687
```

```ts
// Graph author — zero checkpointer code
export const graph: GraphFactory = async (config, options) => {
  const model = createModel(config);
  return new StateGraph(AgentState)
    .addNode("model", (state) => model.invoke(state.messages))
    .addEdge(START, "model")
    .addEdge("model", END)
    .compile({ checkpointer: options?.checkpointer }); // auto-injected Neo4j
};
```

### Scenario 2: Stateless utility graph overrides to memory

```ts
registerGraph("one-shot-summarizer", summarizerFactory, {
  checkpointer: "memory",
});
// This graph always uses MemorySaver, even if runtime default is Neo4j.
// Appropriate for stateless tools that don't need persistence.
```

### Scenario 3: Research agent with dedicated Neo4j database

```ts
registerGraph("research-agent", researchFactory, {
  checkpointer: "neo4j",
  checkpointerConfig: {
    database: "research_data",  // separate Neo4j database for isolation
  },
});
```

### Scenario 4: Graph explicitly opts out of persistence

```ts
registerGraph("echo-bot", echoFactory, {
  checkpointer: "none",
});
// options.checkpointer will be null — graph.compile() runs stateless.
// This is intentional and documented, not a silent failure.
```

### Scenario 5: Decorator-style for inline graph definitions

```ts
import { withCheckpointer } from "@/graphs/checkpointer";

export const graph = withCheckpointer("neo4j")(
  async (config, { checkpointer }) => {
    // checkpointer is guaranteed to be a Neo4j saver
    return workflow.compile({ checkpointer });
  }
);
```

---

## Open Questions

1. **Should `resolveGraphFactory()` return the full `ResolvedGraph` object
   or should the injection happen inside a new `buildAndRunGraph()` helper
   that the route handlers call?** Returning `ResolvedGraph` is more
   flexible but means every route handler has to do the injection. A
   higher-level helper is DRYer but less flexible.

2. **Should per-graph checkpointer config be stored in the graph registry
   or in the assistant's `config.configurable`?** Registry is simpler and
   code-driven. Assistant config is dynamic and per-tenant. Could support
   both with priority: assistant config > graph registration > runtime default.

3. **Should `withCheckpointer()` validate the provider name at decoration
   time (import time) or at first invocation?** Import-time is safer (fail
   fast) but requires the provider registry to be initialized before graph
   modules are imported.

4. **`MemorySaver` as shared singleton**: If two graphs both use `"memory"`,
   do they share the same `MemorySaver` instance (and thus share state)?
   Or does each graph get its own instance? Shared is simpler; per-graph
   is more isolated. LangGraph uses `thread_id` for isolation so shared
   is probably fine.

5. **Three-level priority chain**: Should the resolution be
   `assistant_config > graph_registration > runtime_default`? This allows
   operators to override per-graph preferences via assistant configuration
   without changing code. Good for multi-tenant scenarios where different
   tenants need different backends for the same graph.

---

## Related Goals

| Goal | Relation |
|------|----------|
| Goal 49 ✅ | Python checkpointer provider abstraction — pattern to port |
| Goal 50 🟡 | vNext Neo4j + TS runtime — provides the Neo4j saver implementation |
| Goal 29 ⚪ | Dynamic graph loading — consumers of per-graph config |
| Goal 27 ✅ | TS runtime v0.1.0 — baseline graph registry to extend |
| Goal 33 🟡 | TS Postgres performance — `BunPoolAdapter` being replaced |

---

## References

- Python provider abstraction: `apps/python/src/server/checkpointer_provider.py`
- Python Neo4j provider: `apps/python/src/server/neo4j_checkpointer.py`
- TS graph registry: `apps/ts/src/graphs/registry.ts`
- TS graph types: `apps/ts/src/graphs/types.ts`
- TS graph cache: `apps/ts/src/graphs/graph-cache.ts`
- LangGraph.js checkpoint base: `@langchain/langgraph-checkpoint`
- LangGraph.js compile API: `graph.compile({ checkpointer })`
- Operator docs: `docs/CHECKPOINTER_PROVIDERS.md`

---

## Handoff for Next Session

### Starting point
This goal is in **planning** status. The design is complete. Implementation
depends on Goal 50 T-01 (neo4j-driver Bun compat) being done first.

### Best first move
If Goal 50 T-01 is not yet done, start there. Then:

1. **T-01**: Create `apps/ts/src/checkpointer-provider.ts` — port the
   registry pattern from Python's `checkpointer_provider.py`.
2. **T-02**: Implement `"memory"` provider (trivial — `MemorySaver` singleton).
3. **T-04**: Implement `"none"` provider (yields `null`).
4. **T-05**: Extend `registerGraph()` signature.

These four tasks can be done without a running Neo4j instance.

### Key files to read
- `apps/python/src/server/checkpointer_provider.py` — pattern to port
- `apps/ts/src/graphs/registry.ts` — extend this
- `apps/ts/src/graphs/types.ts` — extend `GraphFactoryOptions` and add `GraphRegistrationOptions`
- `apps/ts/src/routes/streams.ts` — route handler to update for injection

### Important facts
- **No backward compat needed** — clean slate
- **TS/Bun is the only runtime target** (Goal 50)
- **Neo4j is the production default** — `"memory"` is dev/testing only
- **Graph registry already supports lazy loading** — extend, don't replace
- **Graph cache is orthogonal** — caching is by config hash, checkpointer choice doesn't affect it
- **Three DX options designed** (registration-time, decorator, defineGraph) — implement at least Option A, ideally all three
- **Fail-fast is non-negotiable** — never silently degrade to stateless

---

## Completed Work Log

### 2026-04-06 — Provider Registry + Built-in Providers (T-01, T-02, T-03, T-04, T-12)

**Branch:** `feat/goal-51-checkpointer-provider-registry`

**Files created:**
- `apps/ts/src/checkpointer/provider-registry.ts` — Core registry (Map-based, register/resolve/create)
- `apps/ts/src/checkpointer/providers/memory.ts` — MemorySaver singleton provider
- `apps/ts/src/checkpointer/providers/none.ts` — Explicit null provider
- `apps/ts/src/checkpointer/providers/neo4j.ts` — Neo4jSaver per-request provider (uses `@luke_skywalker88/langgraph-checkpoint-neo4j`)
- `apps/ts/src/checkpointer/index.ts` — Barrel with re-exports + eager registration
- `apps/ts/tests/checkpointer-provider.test.ts` — 21 tests (all pass)

**Dependencies added:**
- `@luke_skywalker88/langgraph-checkpoint-neo4j@0.0.1` (published Neo4j checkpointer)
- `neo4j-driver@^5.28.0` (pinned to v5 for checkpointer compat)

**Key decisions:**
- Used interface-based providers (not decorators) — TS decorators are experimental in Bun
- `CheckpointerHandle` pattern (saver + cleanup) instead of async context managers
- Neo4j self-registers as default via `{ default: true }`
- Memory is the fallback default when no other default is registered
- Per-request Neo4j lifecycle (create → setup → use → close in finally)
- Fail-fast: missing env vars throw immediately, probe failures prevent startup

**Test results:**
- 21 new provider registry tests: ✅ all pass
- Full suite: 2345/2345 tests pass (0 regressions)
- TypeScript: zero errors