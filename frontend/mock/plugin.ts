import type { Plugin } from "vite";
import { attachMock } from "./routes.ts";

// Vite plugin for `npm run dev:mock` and for Playwright's preview server.

export function mockApi(): Plugin {
  return {
    name: "bioparser-mock-api",
    apply: "serve",
    transformIndexHtml() {
      // Only the hot-reload server injects a key. Preview leaves the key screen alone.
      if (process.env.BIOPARSER_MOCK_INJECT_KEY === "0") return [];
      return [
        {
          tag: "script",
          injectTo: "head",
          children:
            "if (!sessionStorage.getItem('bioparser.apiKey')) sessionStorage.setItem('bioparser.apiKey', 'mock');",
        },
      ];
    },
    configureServer(server) {
      attachMock(server.middlewares);
    },
    configurePreviewServer(server) {
      attachMock(server.middlewares);
    },
  };
}
