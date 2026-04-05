/**
 * Memory checkpointer provider — in-memory state using LangGraph's MemorySaver.
 *
 * The MemorySaver is a module-level singleton: state persists across requests
 * but is lost on server restart. Useful for development, testing, and
 * explicitly stateless graph deployments.
 *
 * @module
 */

import { MemorySaver } from "@langchain/langgraph";
import { registerCheckpointerProvider } from "../provider-registry";
import type { CheckpointerProvider, CheckpointerHandle } from "../provider-registry";

// Module-level singleton — persists across requests, lost on restart
let memorySaver: MemorySaver | null = null;

function getOrCreateMemorySaver(): MemorySaver {
  if (memorySaver === null) {
    memorySaver = new MemorySaver();
    console.log("[checkpointer:memory] Created MemorySaver singleton");
  }
  return memorySaver;
}

const memoryProvider: CheckpointerProvider = {
  name: "memory",

  async create(_config?: Record<string, unknown>): Promise<CheckpointerHandle> {
    return {
      saver: getOrCreateMemorySaver(),
      cleanup: async () => {
        // No-op — singleton must persist across requests
      },
    };
  },
  // No probe() — in-memory is always available
};

// Self-register on import
registerCheckpointerProvider(memoryProvider);

/**
 * Reset the memory provider singleton. FOR TESTING ONLY.
 */
export function _resetMemoryProvider(): void {
  memorySaver = null;
}
