import { bindings, defineConfig, defineWorker, exports, triggers } from "cf/config";

export default defineConfig({
  worker: defineWorker({
    name: "paprika-index-worker",
    entrypoint: "./src/index.ts",
    compatibilityDate: "2026-12-04",
    compatibilityFlags: ["enable_ctx_exports"],
    workersDev: true, // the MCP server calls the workers.dev URL
    previewUrls: false, // nothing uses previews, and they would share production KV and R2
    env: {
      INDEX: bindings.kv({ id: "a8c09b73f7e1442283f00524da90bcd8" }),
      STATE: bindings.r2({ name: "paprika-index-staging" }),
      INDEX_SECRET: bindings.secret(),
    },
    exports: {
      IndexWorkflow: exports.workflow({ name: "paprika-recipe-index" }),
    },
    triggers: [triggers.scheduled({ schedule: "0 3 * * *" })],
    observability: { enabled: true, traces: { enabled: true } },
  }),
});
