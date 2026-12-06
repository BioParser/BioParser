import { defineConfig, devices } from "@playwright/test";

// Browser tests for what jsdom cannot see: layout. They run against the built UI, so run
// `npm run build` first. BIOPARSER_MOCK answers /api from the same fixtures as npm run
// dev:mock. One worker and POST /_mock/reset before each test keep that in memory state
// from leaking between specs. The preview server does not inject an API key, so the key
// screen spec can open with an empty session.
const PORT = 4174;

export default defineConfig({
  testDir: "e2e",
  workers: 1,
  forbidOnly: Boolean(process.env.CI),
  reporter: process.env.CI ? "github" : "list",
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    trace: "off",
  },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: {
    command: `npx vite preview --host 127.0.0.1 --port ${PORT} --strictPort`,
    url: `http://127.0.0.1:${PORT}/ui/`,
    reuseExistingServer: !process.env.CI,
    env: {
      ...process.env,
      BIOPARSER_MOCK: "1",
      BIOPARSER_MOCK_INJECT_KEY: "0",
    },
  },
});
