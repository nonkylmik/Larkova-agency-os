import { fileURLToPath, URL } from "node:url";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

import { securityHeadersPlugin } from "./src/app/csp";

// Environment files live at the repository root (see .env.example).
const envDir = fileURLToPath(new URL("../..", import.meta.url));

export default defineConfig(({ mode }) => {
  // Load all variables (not only VITE_*) for config-time use. Only VITE_* values
  // are ever exposed to browser code.
  const env = loadEnv(mode, envDir, "");
  const apiProxyTarget = env.API_PROXY_TARGET || "http://127.0.0.1:8000";

  return {
    envDir,
    plugins: [react(), tailwindcss(), securityHeadersPlugin()],
    resolve: {
      alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
    },
    server: {
      port: 5173,
      strictPort: true,
      proxy: {
        "/api": { target: apiProxyTarget, changeOrigin: true },
      },
      // Bind mounts from Windows/macOS hosts do not emit file events reliably.
      watch: env.WEB_DEV_POLLING === "true" ? { usePolling: true, interval: 300 } : undefined,
    },
    preview: { port: 4173 },
    // Never inline assets as data: URIs: the production CSP only allows same-origin files.
    build: { sourcemap: true, assetsInlineLimit: 0 },
    test: {
      environment: "jsdom",
      setupFiles: ["./tests/setup.ts"],
      include: ["tests/**/*.test.{ts,tsx}"],
      restoreMocks: true,
      css: false,
    },
  };
});
