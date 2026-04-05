/**
 * Neo4j checkpointer provider — persistent graph-native checkpoint storage.
 *
 * Uses `Neo4jSaver` from `@luke_skywalker88/langgraph-checkpoint-neo4j`
 * as a drop-in `BaseCheckpointSaver` implementation backed by Neo4j.
 *
 * Lifecycle: **per-request** — each call to `create()` returns a fresh
 * `Neo4jSaver` instance. The cleanup function closes the driver session.
 * This avoids event-loop binding and ensures clean shutdown.
 *
 * @module
 */

import { Neo4jSaver } from "@luke_skywalker88/langgraph-checkpoint-neo4j";
import { registerCheckpointerProvider } from "../provider-registry";
import type { CheckpointerProvider, CheckpointerHandle } from "../provider-registry";

// ---------------------------------------------------------------------------
// Configuration helpers
// ---------------------------------------------------------------------------

interface Neo4jCheckpointerConfig {
  uri: string;
  username: string;
  password: string;
}

/**
 * Read Neo4j connection config from environment variables.
 * @throws Error if required variables (NEO4J_URI, NEO4J_PASSWORD) are missing.
 */
function loadNeo4jConfig(): Neo4jCheckpointerConfig {
  const uri = process.env.NEO4J_URI?.trim();
  const username = process.env.NEO4J_USERNAME?.trim() || "neo4j";
  const password = process.env.NEO4J_PASSWORD?.trim();

  if (!uri) {
    throw new Error(
      "[checkpointer:neo4j] NEO4J_URI environment variable is required " +
      "when CHECKPOINTER_PROVIDER=neo4j. " +
      "Example: NEO4J_URI=bolt://localhost:7687"
    );
  }

  if (!password) {
    throw new Error(
      "[checkpointer:neo4j] NEO4J_PASSWORD environment variable is required " +
      "when CHECKPOINTER_PROVIDER=neo4j."
    );
  }

  return { uri, username, password };
}

/**
 * Create a Neo4jSaver from the standard env var config.
 */
function createNeo4jSaver(config: Neo4jCheckpointerConfig): Neo4jSaver {
  return Neo4jSaver.fromConnString(config.uri, {
    username: config.username,
    password: config.password,
  });
}

// ---------------------------------------------------------------------------
// Provider implementation
// ---------------------------------------------------------------------------

const neo4jProvider: CheckpointerProvider = {
  name: "neo4j",

  async create(_providerConfig?: Record<string, unknown>): Promise<CheckpointerHandle> {
    const config = loadNeo4jConfig();
    const saver = createNeo4jSaver(config);

    // Run setup to ensure schema/indexes exist (idempotent)
    await saver.setup();

    console.log(
      `[checkpointer:neo4j] Created per-request Neo4jSaver → ${config.uri}`
    );

    return {
      saver,
      cleanup: async () => {
        try {
          await saver.close();
        } catch (error: unknown) {
          const message = error instanceof Error ? error.message : String(error);
          console.warn(`[checkpointer:neo4j] Cleanup error (non-fatal): ${message}`);
        }
      },
    };
  },

  async probe(): Promise<void> {
    console.log("[checkpointer:neo4j] Probing Neo4j connectivity...");
    const config = loadNeo4jConfig();
    const saver = createNeo4jSaver(config);

    try {
      // setup() runs idempotent schema migrations and verifies connectivity
      await saver.setup();
      console.log(
        `[checkpointer:neo4j] ✓ Neo4j reachable at ${config.uri} — schema ready`
      );
    } catch (error: unknown) {
      const message = error instanceof Error ? error.message : String(error);
      throw new Error(
        `[checkpointer:neo4j] Failed to connect to Neo4j at ${config.uri}: ${message}. ` +
        "The server cannot start with CHECKPOINTER_PROVIDER=neo4j when Neo4j is unreachable."
      );
    } finally {
      try {
        await saver.close();
      } catch {
        // Ignore cleanup errors during probe
      }
    }
  },
};

// Self-register as the DEFAULT provider on import.
// When this module is imported, Neo4j becomes the production default.
// If Neo4j env vars are not set, the probe will fail at startup (fail-fast).
registerCheckpointerProvider(neo4jProvider, { default: true });
