# Checkpointer Provider Abstraction

> **Neo4j version**: Tested against Neo4j 2026 Community Edition
> (`neo4j:2026-community` Docker image) with the `neo4j` Python driver 6.1.0.

The runtime supports pluggable LangGraph checkpointer backends. By default
the checkpointer uses **Postgres** (same database as the store layer). An
alternative **Neo4j** backend is available for teams that want graph-native
persistence for checkpoint data.

> **Key distinction**: The *checkpointer* (LangGraph thread/graph state) is
> pluggable. The *store* layer (assistants, threads, runs, cron metadata)
> always uses Postgres. When you switch the checkpointer to Neo4j, only
> checkpoint data moves — everything else stays in Postgres.

---

## Quick Start

### Default (Postgres)

No extra configuration needed. The runtime uses Postgres for both the store
and the checkpointer when `DATABASE_URL` is set:

```env
DATABASE_URL=postgresql://user:pass@localhost:5432/mydb
```

### Switch to Neo4j

Set three environment variables:

```env
CHECKPOINTER_PROVIDER=neo4j
NEO4J_URI=bolt://localhost:7687
NEO4J_USERNAME=neo4j
NEO4J_PASSWORD=password
```

The runtime will:

1. Probe Neo4j connectivity at startup.
2. Run idempotent schema setup (indexes, constraints).
3. Use `AsyncNeo4jSaver` for all per-request checkpointer operations.
4. Continue using Postgres for the store layer.

---

## Environment Variables

| Variable                | Default      | Description                                              |
|-------------------------|--------------|----------------------------------------------------------|
| `CHECKPOINTER_PROVIDER` | `postgres`   | Active checkpointer backend: `postgres` or `neo4j`.     |
| `DATABASE_URL`          | *(empty)*    | Postgres connection string. Required for store + Postgres checkpointer. |
| `NEO4J_URI`             | *(empty)*    | Neo4j bolt connection URI (e.g. `bolt://localhost:7687`). |
| `NEO4J_USERNAME`        | `neo4j`      | Neo4j authentication username.                           |
| `NEO4J_PASSWORD`        | *(empty)*    | Neo4j authentication password.                           |

---

## Startup Behavior

### Fail-Fast Semantics

When `CHECKPOINTER_PROVIDER=neo4j` is set but Neo4j fails to initialise
(bad credentials, unreachable host, missing config), the server **refuses
to start** and logs a `CRITICAL` error:

```
CRITICAL: CHECKPOINTER_PROVIDER=neo4j but Neo4j failed to initialise.
Check NEO4J_URI, NEO4J_USERNAME, NEO4J_PASSWORD and Neo4j connectivity.
The server cannot start with a broken explicitly-requested checkpointer provider.
```

This prevents silent degradation where the operator expects Neo4j
persistence but the server quietly runs with no checkpointer (data loss).

### Graceful Degradation (Default Provider)

When `CHECKPOINTER_PROVIDER` is unset (defaults to `postgres`) and
`DATABASE_URL` is also unset, the server starts with **in-memory storage**
— no persistence at all. This is intentional for local development and
testing.

---

## Health & Info Endpoints

### `GET /health`

Returns persistence status with separate fields for the store and
checkpointer layers:

```json
{
  "status": "ok",
  "store": "postgres",
  "checkpointer": "neo4j",
  "persistence": "postgres+neo4j"
}
```

| Field          | Values                                      | Description                             |
|----------------|---------------------------------------------|-----------------------------------------|
| `store`        | `postgres`, `in-memory`                     | Store backend (assistants, threads, runs). |
| `checkpointer` | `postgres`, `neo4j`, `none`                | LangGraph checkpoint backend.           |
| `persistence`  | `postgres`, `in-memory`, `postgres+neo4j`, etc. | Composite label for backward compatibility. |

When both layers use the same backend, `persistence` collapses to a single
name (e.g. `"postgres"`). In mixed deployments it shows both
(e.g. `"postgres+neo4j"`).

### `GET /info`

The `capabilities` and `config` sections include checkpointer details:

```json
{
  "capabilities": {
    "persistence": true,
    "store": "postgres",
    "checkpointer": "neo4j",
    "streaming": true
  },
  "config": {
    "postgres_configured": true,
    "postgres_connected": true,
    "neo4j_configured": true,
    "neo4j_connected": true
  }
}
```

---

## Mixed Deployment Architecture

```
┌─────────────────────────────────────────┐
│              Runtime Server              │
│                                          │
│  ┌────────────────┐  ┌────────────────┐ │
│  │  Store Layer    │  │ Checkpointer   │ │
│  │  (always PG)   │  │ (pluggable)    │ │
│  │                │  │                │ │
│  │  • assistants  │  │  • thread state│ │
│  │  • threads     │  │  • graph state │ │
│  │  • runs        │  │  • checkpoints │ │
│  │  • crons       │  │  • writes      │ │
│  │  • store KV    │  │                │ │
│  └───────┬────────┘  └───────┬────────┘ │
│          │                   │          │
└──────────┼───────────────────┼──────────┘
           │                   │
     ┌─────▼─────┐      ┌─────▼─────┐
     │ Postgres   │      │  Neo4j    │
     │ DATABASE_  │      │ NEO4J_URI │
     │ URL        │      │           │
     └───────────┘      └───────────┘
```

### What Moves to Neo4j

Only LangGraph checkpoint data:

- `Checkpoint` nodes (serialised graph state snapshots)
- `CheckpointBlob` nodes (large binary payloads)
- `CheckpointWrite` nodes (pending writes / channels)
- `CheckpointMigration` nodes (schema version tracking)

### What Stays in Postgres

Everything else:

- Assistants, threads, runs (CRUD metadata)
- Store key-value namespaces
- Cron job definitions
- Row-level security policies
- Application schema (`langgraph_server`)

### Implications

- **No automatic data migration**: Switching from Postgres checkpointer to
  Neo4j checkpointer does **not** move existing checkpoint data. Existing
  threads will appear to have no prior state in the new backend.
- **Both databases must be available**: In a mixed deployment, the runtime
  needs connectivity to both Postgres (store) and Neo4j (checkpointer).
- **Independent scaling**: Neo4j and Postgres can be scaled, backed up,
  and tuned independently.

---

## Docker Compose Example

```yaml
services:
  runtime:
    build: ./apps/python
    environment:
      DATABASE_URL: postgresql://user:pass@postgres:5432/runtime
      CHECKPOINTER_PROVIDER: neo4j
      NEO4J_URI: bolt://neo4j:7687
      NEO4J_USERNAME: neo4j
      NEO4J_PASSWORD: password
      OPENAI_API_KEY: ${OPENAI_API_KEY}
    depends_on:
      postgres:
        condition: service_healthy
      neo4j:
        condition: service_healthy
    ports:
      - "8081:8081"

  postgres:
    image: postgres:16
    environment:
      POSTGRES_USER: user
      POSTGRES_PASSWORD: pass
      POSTGRES_DB: runtime
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U user -d runtime"]
      interval: 5s
      retries: 5
    volumes:
      - pgdata:/var/lib/postgresql/data

  neo4j:
    image: neo4j:2026-community
    environment:
      NEO4J_AUTH: neo4j/password
      NEO4J_server_memory_heap_initial__size: 256m
      NEO4J_server_memory_heap_max__size: 512m
    healthcheck:
      test: ["CMD-SHELL", "wget --no-verbose --tries=1 --spider http://localhost:7474 || exit 1"]
      interval: 10s
      timeout: 5s
      retries: 5
      start_period: 15s
    ports:
      - "7474:7474"   # Browser UI
      - "7687:7687"   # Bolt protocol
    volumes:
      - neo4jdata:/data

volumes:
  pgdata:
  neo4jdata:
```

---

## Verification Commands

### Check registered providers

```bash
cd apps/python && uv run python -c \
  "from server.checkpointer_provider import get_registered_providers; print(get_registered_providers())"
# Expected: ['neo4j', 'postgres']
```

### Check active provider

```bash
cd apps/python && CHECKPOINTER_PROVIDER=neo4j uv run python -c \
  "from server.checkpointer_provider import get_active_provider_name; print(get_active_provider_name())"
# Expected: neo4j
```

### Verify health endpoint (running server)

```bash
curl -s http://localhost:8081/health | python -m json.tool
# Expected output includes "checkpointer": "neo4j", "store": "postgres"
```

### Run checkpointer tests

```bash
cd apps/python && uv run pytest \
  src/server/tests/test_checkpointer_provider.py \
  src/server/tests/test_neo4j_checkpointer.py \
  -v
```

---

## Adding a Custom Provider

The provider abstraction is extensible. To add a new backend:

```python
# server/my_checkpointer.py
from contextlib import asynccontextmanager
from collections.abc import AsyncGenerator
from server.checkpointer_provider import register_checkpointer_provider

@register_checkpointer_provider("my-backend")
@asynccontextmanager
async def my_checkpointer() -> AsyncGenerator:
    # Create your checkpointer instance
    async with MyCustomSaver.connect(...) as saver:
        yield saver
```

Then import it in `checkpointer_provider.py` alongside the other eager
imports at the bottom of the file:

```python
import server.my_checkpointer as _my_module  # noqa: E402, F401
```

Set `CHECKPOINTER_PROVIDER=my-backend` to activate.

---

## Caveats & Known Limitations

1. **`langgraph-checkpoint-neo4j` is v0.0.0**: The Neo4j checkpointer
   package is early-stage. Pin the version in `pyproject.toml` and test
   upgrades carefully. Integration-tested against Neo4j 2026 Community.

2. **Per-request driver creation**: Both Postgres and Neo4j providers
   create a fresh connection per request. This avoids event-loop binding
   issues with Robyn/Actix but means no connection pooling at the
   checkpointer level. Neo4j's bolt driver handles its own internal
   pooling.

3. **Store is not pluggable (yet)**: The store layer
   (`AsyncPostgresStore`) is intentionally not behind the provider
   abstraction. A separate initiative would be needed to make the store
   backend switchable.

4. **No cross-backend state migration**: There is no built-in tool to
   migrate checkpoint data between Postgres and Neo4j. Switching
   providers starts with a clean checkpoint slate.

5. **Schema setup on each request**: The Neo4j provider calls
   `setup()` implicitly via `from_conn_string`. This is idempotent
   (migration tracking prevents redundant work) but adds a small
   overhead on the first request after a restart.