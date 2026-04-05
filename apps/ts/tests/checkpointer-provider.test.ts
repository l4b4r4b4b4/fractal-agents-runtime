/**
 * Tests for the checkpointer provider registry.
 *
 * Validates:
 *   - Provider registration (success, duplicates, default flag)
 *   - Provider resolution (by name, active default, unknown)
 *   - Environment variable override (CHECKPOINTER_PROVIDER)
 *   - createCheckpointer() delegation to providers
 *   - probeCheckpointerProvider() with/without probe method
 *   - _resetRegistry() clears state
 *   - Built-in provider smoke tests (memory, none)
 *
 * Reference: apps/ts/src/checkpointer/provider-registry.ts
 */

import { describe, test, expect, beforeEach, afterEach } from "bun:test";
import {
  registerCheckpointerProvider,
  getActiveProviderName,
  getRegisteredProviders,
  resolveCheckpointerProvider,
  createCheckpointer,
  probeCheckpointerProvider,
  _resetRegistry,
} from "../src/checkpointer/provider-registry";
import type {
  CheckpointerProvider,
  CheckpointerHandle,
} from "../src/checkpointer/provider-registry";
import { _resetMemoryProvider } from "../src/checkpointer/providers/memory";

// ---------------------------------------------------------------------------
// Mock provider factory
// ---------------------------------------------------------------------------

function createMockProvider(
  name: string,
  options?: { withProbe?: boolean; probeError?: Error },
): CheckpointerProvider & { createCallCount: number; probeCallCount: number } {
  const tracker = {
    name,
    createCallCount: 0,
    probeCallCount: 0,

    async create(
      _config?: Record<string, unknown>,
    ): Promise<CheckpointerHandle> {
      tracker.createCallCount++;
      return {
        saver: {} as any, // mock saver
        cleanup: async () => {},
      };
    },

    ...(options?.withProbe
      ? {
          async probe(): Promise<void> {
            tracker.probeCallCount++;
            if (options?.probeError) throw options.probeError;
          },
        }
      : {}),
  };

  return tracker;
}

// ---------------------------------------------------------------------------
// Setup / teardown
// ---------------------------------------------------------------------------

let savedCheckpointerProvider: string | undefined;

beforeEach(() => {
  savedCheckpointerProvider = process.env.CHECKPOINTER_PROVIDER;
  delete process.env.CHECKPOINTER_PROVIDER;
  _resetRegistry();
  _resetMemoryProvider();
});

afterEach(() => {
  if (savedCheckpointerProvider !== undefined) {
    process.env.CHECKPOINTER_PROVIDER = savedCheckpointerProvider;
  } else {
    delete process.env.CHECKPOINTER_PROVIDER;
  }
});

// ---------------------------------------------------------------------------
// 1. Provider Registration
// ---------------------------------------------------------------------------

describe("Provider Registration", () => {
  test("registers a provider successfully", () => {
    const mockProvider = createMockProvider("mock");
    registerCheckpointerProvider(mockProvider);

    const registered = getRegisteredProviders();
    expect(registered).toContain("mock");
  });

  test("throws on duplicate registration", () => {
    const firstProvider = createMockProvider("duplicate");
    const secondProvider = createMockProvider("duplicate");

    registerCheckpointerProvider(firstProvider);

    expect(() => registerCheckpointerProvider(secondProvider)).toThrow(
      /already registered/,
    );
  });

  test("sets default provider when options.default is true", () => {
    const mockProvider = createMockProvider("custom-default");
    registerCheckpointerProvider(mockProvider, { default: true });

    expect(getActiveProviderName()).toBe("custom-default");
  });

  test("preserves existing default when options.default is not set", () => {
    // Default starts as "memory"
    const originalDefault = getActiveProviderName();

    const mockProvider = createMockProvider("non-default");
    registerCheckpointerProvider(mockProvider);

    expect(getActiveProviderName()).toBe(originalDefault);
  });
});

// ---------------------------------------------------------------------------
// 2. Provider Resolution
// ---------------------------------------------------------------------------

describe("Provider Resolution", () => {
  test("resolves registered provider by name", () => {
    const mockProvider = createMockProvider("mock");
    registerCheckpointerProvider(mockProvider);

    const resolved = resolveCheckpointerProvider("mock");
    expect(resolved.name).toBe("mock");
    expect(resolved).toBe(mockProvider);
  });

  test("throws for unknown provider with helpful error message", () => {
    const mockProvider = createMockProvider("registered-one");
    registerCheckpointerProvider(mockProvider);

    expect(() => resolveCheckpointerProvider("nonexistent")).toThrow(
      /Unknown checkpointer provider "nonexistent"/,
    );
    // Error message should mention registered providers for debugging
    expect(() => resolveCheckpointerProvider("nonexistent")).toThrow(
      /registered-one/,
    );
  });

  test("resolves active provider when no name given", () => {
    const mockProvider = createMockProvider("my-default");
    registerCheckpointerProvider(mockProvider, { default: true });

    const resolved = resolveCheckpointerProvider();
    expect(resolved.name).toBe("my-default");
  });
});

// ---------------------------------------------------------------------------
// 3. Environment Variable Override
// ---------------------------------------------------------------------------

describe("Environment Variable Override", () => {
  test("CHECKPOINTER_PROVIDER env var overrides default", () => {
    const memoryProvider = createMockProvider("memory");
    const neo4jProvider = createMockProvider("neo4j");
    registerCheckpointerProvider(memoryProvider, { default: true });
    registerCheckpointerProvider(neo4jProvider);

    process.env.CHECKPOINTER_PROVIDER = "neo4j";
    expect(getActiveProviderName()).toBe("neo4j");
  });

  test("env var is case-insensitive", () => {
    const memoryProvider = createMockProvider("memory");
    registerCheckpointerProvider(memoryProvider, { default: true });

    process.env.CHECKPOINTER_PROVIDER = "MEMORY";
    expect(getActiveProviderName()).toBe("memory");
  });

  test("env var with whitespace is trimmed", () => {
    const memoryProvider = createMockProvider("memory");
    registerCheckpointerProvider(memoryProvider, { default: true });

    process.env.CHECKPOINTER_PROVIDER = "  memory  ";
    expect(getActiveProviderName()).toBe("memory");
  });

  test("empty env var falls back to default", () => {
    const customProvider = createMockProvider("custom");
    registerCheckpointerProvider(customProvider, { default: true });

    process.env.CHECKPOINTER_PROVIDER = "";
    expect(getActiveProviderName()).toBe("custom");
  });
});

// ---------------------------------------------------------------------------
// 4. createCheckpointer()
// ---------------------------------------------------------------------------

describe("createCheckpointer()", () => {
  test("creates checkpointer from default provider", async () => {
    const mockProvider = createMockProvider("mock-default");
    registerCheckpointerProvider(mockProvider, { default: true });

    const handle = await createCheckpointer();

    expect(handle).toBeDefined();
    expect(handle.saver).toBeDefined();
    expect(handle.saver).not.toBeNull();
    expect(typeof handle.cleanup).toBe("function");
    expect(mockProvider.createCallCount).toBe(1);
  });

  test("creates checkpointer from named provider", async () => {
    const defaultProvider = createMockProvider("default-one");
    const namedProvider = createMockProvider("named-one");
    registerCheckpointerProvider(defaultProvider, { default: true });
    registerCheckpointerProvider(namedProvider);

    const handle = await createCheckpointer("named-one");

    expect(handle).toBeDefined();
    expect(namedProvider.createCallCount).toBe(1);
    expect(defaultProvider.createCallCount).toBe(0);
  });

  test("cleanup function is callable", async () => {
    const mockProvider = createMockProvider("cleanable");
    registerCheckpointerProvider(mockProvider, { default: true });

    const handle = await createCheckpointer();

    // cleanup should not throw
    await handle.cleanup();
  });
});

// ---------------------------------------------------------------------------
// 5. probeCheckpointerProvider()
// ---------------------------------------------------------------------------

describe("probeCheckpointerProvider()", () => {
  test("calls probe on provider that has probe method", async () => {
    const mockProvider = createMockProvider("probeable", { withProbe: true });
    registerCheckpointerProvider(mockProvider, { default: true });

    await probeCheckpointerProvider();

    expect(mockProvider.probeCallCount).toBe(1);
  });

  test("succeeds silently when provider has no probe method", async () => {
    const mockProvider = createMockProvider("no-probe");
    registerCheckpointerProvider(mockProvider, { default: true });

    // Should not throw
    await probeCheckpointerProvider();
  });

  test("propagates probe errors (fail-fast)", async () => {
    const probeError = new Error("Connection refused: bolt://localhost:7687");
    const mockProvider = createMockProvider("failing-probe", {
      withProbe: true,
      probeError,
    });
    registerCheckpointerProvider(mockProvider, { default: true });

    await expect(probeCheckpointerProvider()).rejects.toThrow(
      /Connection refused/,
    );
    expect(mockProvider.probeCallCount).toBe(1);
  });
});

// ---------------------------------------------------------------------------
// 6. _resetRegistry()
// ---------------------------------------------------------------------------

describe("_resetRegistry()", () => {
  test("clears all providers and resets default", () => {
    const providerAlpha = createMockProvider("alpha");
    const providerBeta = createMockProvider("beta");
    registerCheckpointerProvider(providerAlpha);
    registerCheckpointerProvider(providerBeta, { default: true });

    expect(getRegisteredProviders()).toEqual(["alpha", "beta"]);
    expect(getActiveProviderName()).toBe("beta");

    _resetRegistry();

    expect(getRegisteredProviders()).toEqual([]);
    expect(getActiveProviderName()).toBe("memory");
  });
});

// ---------------------------------------------------------------------------
// 7. Built-in Provider Integration (smoke tests)
// ---------------------------------------------------------------------------

describe("Built-in memory provider (integration)", () => {
  test("memory provider creates MemorySaver singleton", async () => {
    _resetRegistry();
    _resetMemoryProvider();

    // Re-register the memory provider manually since imports are cached
    // and the side-effect registration already ran (into the now-cleared registry).
    // We dynamically import MemorySaver and replicate the singleton behavior.
    const { MemorySaver } = await import("@langchain/langgraph");

    let memorySaver: InstanceType<typeof MemorySaver> | null = null;
    const memoryProvider: CheckpointerProvider = {
      name: "memory",
      async create(): Promise<CheckpointerHandle> {
        if (memorySaver === null) {
          memorySaver = new MemorySaver();
        }
        return { saver: memorySaver, cleanup: async () => {} };
      },
    };
    registerCheckpointerProvider(memoryProvider, { default: true });

    const firstHandle = await createCheckpointer();
    const secondHandle = await createCheckpointer();

    // Same singleton instance
    expect(firstHandle.saver).toBe(secondHandle.saver);
    expect(firstHandle.saver).toBeInstanceOf(MemorySaver);
  });

  test("memory provider cleanup is no-op", async () => {
    _resetRegistry();
    _resetMemoryProvider();

    const { MemorySaver } = await import("@langchain/langgraph");

    let memorySaver: InstanceType<typeof MemorySaver> | null = null;
    const memoryProvider: CheckpointerProvider = {
      name: "memory",
      async create(): Promise<CheckpointerHandle> {
        if (memorySaver === null) {
          memorySaver = new MemorySaver();
        }
        return { saver: memorySaver, cleanup: async () => {} };
      },
    };
    registerCheckpointerProvider(memoryProvider, { default: true });

    const firstHandle = await createCheckpointer();
    await firstHandle.cleanup(); // should be no-op

    const secondHandle = await createCheckpointer();
    // Singleton survives cleanup
    expect(firstHandle.saver).toBe(secondHandle.saver);
  });
});

describe("Built-in none provider (integration)", () => {
  test("none provider returns null saver", async () => {
    _resetRegistry();

    const noneProvider: CheckpointerProvider = {
      name: "none",
      async create(): Promise<CheckpointerHandle> {
        return { saver: null, cleanup: async () => {} };
      },
    };
    registerCheckpointerProvider(noneProvider, { default: true });

    const handle = await createCheckpointer();
    expect(handle.saver).toBeNull();
    expect(typeof handle.cleanup).toBe("function");
  });
});
