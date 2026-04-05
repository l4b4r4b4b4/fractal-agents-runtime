/**
 * Checkpointer provider registry for LangGraph persistence.
 *
 * Provides a registry-based abstraction so the runtime can switch between
 * different LangGraph checkpointer backends (e.g., Neo4j, in-memory)
 * without changing graph-building call sites.
 *
 * The active provider is selected via the `CHECKPOINTER_PROVIDER` environment
 * variable. When unset, defaults to the registered default provider.
 *
 * Usage:
 *
 *   import { createCheckpointer } from "@/checkpointer/provider-registry";
 *
 *   const { saver, cleanup } = await createCheckpointer();
 *   try {
 *     const graph = workflow.compile({ checkpointer: saver });
 *     // ... use graph ...
 *   } finally {
 *     await cleanup();
 *   }
 *
 * Ported from: apps/python/src/server/checkpointer_provider.py
 *
 * @module
 */

import type { BaseCheckpointSaver } from "@langchain/langgraph";

// ---------------------------------------------------------------------------
// Type definitions
// ---------------------------------------------------------------------------

/**
 * Result of creating a checkpointer — includes the saver and a cleanup function.
 * The cleanup function MUST be called when the checkpointer is no longer needed
 * (e.g., in a `finally` block). For singleton providers like "memory", cleanup is a no-op.
 *
 * @example
 * ```ts
 * const handle = await createCheckpointer();
 * try {
 *   const graph = workflow.compile({ checkpointer: handle.saver });
 *   await graph.invoke(input);
 * } finally {
 *   await handle.cleanup();
 * }
 * ```
 */
export interface CheckpointerHandle {
  /** The checkpointer saver instance, or null if persistence is explicitly disabled. */
  saver: BaseCheckpointSaver | null;
  /** Cleanup function. Call in a finally block. Safe to call multiple times. */
  cleanup: () => Promise<void>;
}

/**
 * A checkpointer provider knows how to create and optionally probe a checkpointer backend.
 *
 * Implement this interface to add a new persistence backend to the runtime.
 *
 * @example
 * ```ts
 * const memoryProvider: CheckpointerProvider = {
 *   name: "memory",
 *   async create() {
 *     return { saver: new MemorySaver(), cleanup: async () => {} };
 *   },
 * };
 * registerCheckpointerProvider(memoryProvider, { default: true });
 * ```
 */
export interface CheckpointerProvider {
  /** Human-readable provider name (e.g., "neo4j", "memory", "none"). */
  readonly name: string;

  /**
   * Create a checkpointer instance.
   * For per-request providers (like Neo4j), this creates a new instance each time.
   * For singleton providers (like memory), this returns the same instance.
   * @param config - Optional provider-specific configuration.
   */
  create(config?: Record<string, unknown>): Promise<CheckpointerHandle>;

  /**
   * Optional startup probe. Called once at server startup to verify the backend
   * is reachable and run any schema migrations. If this throws, the server
   * refuses to start (fail-fast).
   */
  probe?(): Promise<void>;
}

// ---------------------------------------------------------------------------
// Module-level registry state
// ---------------------------------------------------------------------------

/** Map of provider name → provider instance. */
const providers: Map<string, CheckpointerProvider> = new Map();

/** Name of the default provider (used when CHECKPOINTER_PROVIDER env var is unset). */
let defaultProviderName = "memory";

// ---------------------------------------------------------------------------
// Public API
// ---------------------------------------------------------------------------

/**
 * Register a checkpointer provider.
 *
 * Each provider is identified by a unique name string. The runtime resolves
 * providers by name at request time using {@link createCheckpointer}.
 *
 * @param provider - The provider to register.
 * @param options - Optional. Set `{ default: true }` to make this the default.
 * @throws Error if a provider with the same name is already registered.
 *
 * @example
 * ```ts
 * import { registerCheckpointerProvider } from "@/checkpointer/provider-registry";
 *
 * registerCheckpointerProvider({
 *   name: "memory",
 *   async create() {
 *     return { saver: new MemorySaver(), cleanup: async () => {} };
 *   },
 * }, { default: true });
 * ```
 */
export function registerCheckpointerProvider(
  provider: CheckpointerProvider,
  options?: { default?: boolean },
): void {
  if (!provider.name) {
    throw new Error("Checkpointer provider name must not be empty");
  }

  if (providers.has(provider.name)) {
    throw new Error(
      `Checkpointer provider "${provider.name}" is already registered. ` +
        `Registered providers: [${getRegisteredProviders().join(", ")}]`,
    );
  }

  providers.set(provider.name, provider);

  if (options?.default) {
    defaultProviderName = provider.name;
  }

  console.log(`Registered checkpointer provider: "${provider.name}"${options?.default ? " (default)" : ""}`);
}

/**
 * Get the name of the active provider.
 *
 * Resolution order:
 * 1. `CHECKPOINTER_PROVIDER` environment variable (trimmed, lowercased)
 * 2. The registered default provider name
 * 3. `"memory"` (initial default before any provider sets itself as default)
 *
 * @returns The provider name string that {@link createCheckpointer} will resolve.
 *
 * @example
 * ```ts
 * // With CHECKPOINTER_PROVIDER=neo4j
 * getActiveProviderName(); // => "neo4j"
 *
 * // Without the env var set
 * getActiveProviderName(); // => "memory" (or whatever the registered default is)
 * ```
 */
export function getActiveProviderName(): string {
  const envValue = (process.env.CHECKPOINTER_PROVIDER ?? "").trim().toLowerCase();
  return envValue || defaultProviderName;
}

/**
 * Get the list of registered provider names (sorted alphabetically).
 *
 * Useful for diagnostics, startup logging, and error messages.
 *
 * @returns Sorted array of registered provider name strings.
 *
 * @example
 * ```ts
 * registerCheckpointerProvider(memoryProvider);
 * registerCheckpointerProvider(neo4jProvider);
 * getRegisteredProviders(); // => ["memory", "neo4j"]
 * ```
 */
export function getRegisteredProviders(): string[] {
  return [...providers.keys()].sort();
}

/**
 * Resolve the active checkpointer provider.
 *
 * Looks up the provider registered under the given name (or the active
 * provider name when no override is supplied). Throws immediately if the
 * name does not match any registered provider — fail-fast prevents silent
 * misconfiguration.
 *
 * @param name - Optional override. If not provided, uses {@link getActiveProviderName}.
 * @returns The registered {@link CheckpointerProvider}.
 * @throws Error if the requested provider is not registered.
 *
 * @example
 * ```ts
 * const provider = resolveCheckpointerProvider("neo4j");
 * const { saver, cleanup } = await provider.create();
 * ```
 */
export function resolveCheckpointerProvider(name?: string): CheckpointerProvider {
  const providerName = name ?? getActiveProviderName();
  const provider = providers.get(providerName);

  if (!provider) {
    const registered = getRegisteredProviders();
    throw new Error(
      `Unknown checkpointer provider "${providerName}". ` +
        `Registered providers: [${registered.join(", ")}]`,
    );
  }

  console.log(`Resolved checkpointer provider: "${providerName}"`);
  return provider;
}

/**
 * Create a checkpointer from the active (or specified) provider.
 *
 * This is the **primary entry point** for runtime code. It resolves the
 * active provider and delegates to its {@link CheckpointerProvider.create}
 * method.
 *
 * @param name - Optional provider name override.
 * @param config - Optional provider-specific config passed to the provider's `create()`.
 * @returns A {@link CheckpointerHandle} with the saver and cleanup function.
 *
 * @example
 * ```ts
 * const { saver, cleanup } = await createCheckpointer();
 * try {
 *   const graph = workflow.compile({ checkpointer: saver });
 *   const result = await graph.invoke(input);
 * } finally {
 *   await cleanup();
 * }
 * ```
 *
 * @example
 * ```ts
 * // With explicit provider name and config
 * const { saver, cleanup } = await createCheckpointer("neo4j", {
 *   connectionUri: "bolt://localhost:7687",
 * });
 * ```
 */
export async function createCheckpointer(
  name?: string,
  config?: Record<string, unknown>,
): Promise<CheckpointerHandle> {
  const provider = resolveCheckpointerProvider(name);
  const handle = await provider.create(config);

  console.log(
    `Checkpointer acquired from provider "${provider.name}": ${
      handle.saver !== null
        ? handle.saver.constructor.name
        : "null (persistence disabled)"
    }`,
  );

  return handle;
}

/**
 * Probe the active provider at startup. Call once during server init.
 *
 * If the provider has a {@link CheckpointerProvider.probe | probe()} method,
 * it is called. If it throws, the error propagates (fail-fast). Providers
 * without a `probe()` method are silently skipped.
 *
 * @param name - Optional provider name override.
 *
 * @example
 * ```ts
 * // In server startup
 * try {
 *   await probeCheckpointerProvider();
 *   console.log("Checkpointer backend is reachable");
 * } catch (error) {
 *   console.error("Checkpointer backend probe failed:", error);
 *   process.exit(1);
 * }
 * ```
 */
export async function probeCheckpointerProvider(name?: string): Promise<void> {
  const provider = resolveCheckpointerProvider(name);

  if (provider.probe) {
    console.log(`Probing checkpointer provider "${provider.name}"...`);
    await provider.probe();
    console.log(`Checkpointer provider "${provider.name}" probe succeeded`);
  } else {
    console.log(`Checkpointer provider "${provider.name}" has no probe — skipping`);
  }
}

// ---------------------------------------------------------------------------
// Testing helpers
// ---------------------------------------------------------------------------

/**
 * Reset the registry to empty state. **FOR TESTING ONLY.**
 *
 * Clears all registered providers and resets the default provider name
 * back to `"memory"`.
 *
 * @example
 * ```ts
 * afterEach(() => {
 *   _resetRegistry();
 * });
 * ```
 */
export function _resetRegistry(): void {
  providers.clear();
  defaultProviderName = "memory";
}
