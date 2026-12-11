import { defineConfig } from '@playwright/test';

/**
 * Layout screenshots (plan §5.13 "用伪语言构建后截图，检查中文的换行和排版"). Runs the mock dev
 * server with the pseudo-locale enabled and screenshots every top-level page in `en-XA` and `zh-CN`
 * at two viewports, failing on clipped text / horizontal overflow / raw message keys.
 *
 * Local: `ORANGE_SCREENS_CHANNEL=chrome pnpm --dir web screens` (uses the installed Google Chrome,
 * no browser download). CI installs the bundled chromium. Not part of `pnpm test` / `pytest`.
 */
const PORT = 5173;

export default defineConfig({
  testDir: './e2e',
  testMatch: '*.pw.ts',
  outputDir: './test-results',
  globalTeardown: './e2e/global-teardown.ts',
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  timeout: 60000,
  use: {
    baseURL: `http://127.0.0.1:${PORT}`,
    // ORANGE_SCREENS_CHANNEL=chrome uses the installed Chrome; otherwise Playwright's chromium.
    channel: process.env.ORANGE_SCREENS_CHANNEL || undefined,
    trace: 'retain-on-failure',
    locale: 'en-US',
  },
  webServer: {
    command: `pnpm exec vite --port ${PORT} --strictPort`,
    url: `http://127.0.0.1:${PORT}`,
    reuseExistingServer: !process.env.CI,
    env: { VITE_ORANGE_MOCK: '1', VITE_ORANGE_PSEUDO: '1' },
    timeout: 120000,
  },
});
