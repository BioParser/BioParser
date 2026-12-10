import react from "@vitejs/plugin-react";
import type { PluginOption } from "vite";
import { defineConfig } from "vitest/config";

// Host `npm run dev` proxies to the API on this machine. Compose sets
// BIOPARSER_DEV_API_ORIGIN=http://bioparser:8080 because 127.0.0.1 inside the
// frontend container is that container.
const devApiOrigin = process.env.BIOPARSER_DEV_API_ORIGIN || "http://127.0.0.1:8080";

export default defineConfig(async () => {
  // The plugin reads the fixture PDF at import time. Docker leaves tests/ out, so the
  // production build must not load it. BIOPARSER_MOCK=1 (npm run dev:mock) answers /api
  // from fixture data, with no backend.
  const plugins: PluginOption[] = [react()];
  if (process.env.BIOPARSER_MOCK) {
    const { mockApi } = await import("./mock/plugin.ts");
    plugins.push(mockApi());
  }
  return {
    base: "/ui/",
    plugins,
    server: {
      proxy: { "/api": devApiOrigin, "/ready": devApiOrigin },
    },
    test: {
      environment: "jsdom",
      setupFiles: ["src/test/setup.ts"],
      // Unit tests only. The browser tests in e2e/ run under Playwright (npm run test:e2e).
      include: ["src/**/*.test.{ts,tsx}"],
      // Vitest stubs CSS files. contrast.test.ts reads the design tokens, so this one is real.
      css: { include: [/tokens\.css/] },
    },
  };
});
