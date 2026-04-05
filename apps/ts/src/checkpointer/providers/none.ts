/**
 * None checkpointer provider — explicitly disables persistence.
 *
 * Returns `null` as the checkpointer saver, signaling to LangGraph that
 * no checkpoint storage should be used. This is for deployments that
 * intentionally want stateless graph execution.
 *
 * Unlike omitting the checkpointer (which could be a bug), using `"none"`
 * is an explicit operator decision — no warnings are logged.
 *
 * @module
 */

import { registerCheckpointerProvider } from "../provider-registry";
import type { CheckpointerProvider, CheckpointerHandle } from "../provider-registry";

const noneProvider: CheckpointerProvider = {
  name: "none",

  async create(_config?: Record<string, unknown>): Promise<CheckpointerHandle> {
    return {
      saver: null,
      cleanup: async () => {
        // No-op — nothing to clean up
      },
    };
  },
  // No probe() — nothing to probe
};

// Self-register on import
registerCheckpointerProvider(noneProvider);
