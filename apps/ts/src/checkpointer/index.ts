/**
 * Checkpointer provider subsystem for the Fractal Agents Runtime.
 *
 * Re-exports the provider registry API and eagerly registers all built-in
 * providers via side-effect imports (same pattern as the Python runtime's
 * `checkpointer_provider.py`).
 *
 * ## Built-in Providers
 *
 * | Provider   | Backend       | Lifecycle    | Default |
 * |------------|---------------|--------------|---------|
 * | `"memory"` | `MemorySaver` | Singleton    | Yes (fallback) |
 * | `"none"`   | `null`        | N/A          | No |
 * | `"neo4j"`  | `Neo4jSaver`  | Per-request  | Yes (overrides memory when imported) |
 *
 * ## Usage
 *
 * ```ts
 * import {
 *   createCheckpointer,
 *   probeCheckpointerProvider,
 *   getActiveProviderName,
 * } from "@/checkpointer";
 *
 * // At startup — validate the active backend
 * await probeCheckpointerProvider();
 *
 * // Per request — get a saver + cleanup handle
 * const { saver, cleanup } = await createCheckpointer();
 * try {
 *   const graph = workflow.compile({ checkpointer: saver });
 *   // ... invoke graph ...
 * } finally {
 *   await cleanup();
 * }
 * ```
 *
 * @module
 */

// ── Public API re-exports from the provider registry ──────────────────────
export {
  type CheckpointerHandle,
  type CheckpointerProvider,
  createCheckpointer,
  getActiveProviderName,
  getRegisteredProviders,
  probeCheckpointerProvider,
  registerCheckpointerProvider,
  resolveCheckpointerProvider,
  _resetRegistry,
} from "./provider-registry";

// ── Eager side-effect imports — register built-in providers ───────────────
// Order matters: "memory" registers first (baseline default), then "none",
// then "neo4j" (which sets itself as the new default via { default: true }).
import "./providers/memory";
import "./providers/none";
import "./providers/neo4j";
