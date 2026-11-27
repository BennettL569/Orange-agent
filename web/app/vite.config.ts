import path from 'node:path';
import { fileURLToPath } from 'node:url';
import tailwindcss from '@tailwindcss/vite';
import react from '@vitejs/plugin-react';
import { loadEnv, searchForWorkspaceRoot } from 'vite';
import { defineConfig } from 'vitest/config';

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, '../..');
/** Shared message catalogs (content/locales/<locale>/<ns>.json), bundled at build time. */
const localesDir = path.join(repoRoot, 'content', 'locales');
/** Orange server for `pnpm dev` without mocks: `ORANGE_API=http://127.0.0.1:<port> pnpm dev`. */
const apiTarget = process.env.ORANGE_API ?? 'http://127.0.0.1:8765';

export default defineConfig(({ command, mode }) => {
  // The in-browser mock backend must never end up in orange_server/static: refuse a production
  // build with VITE_ORANGE_MOCK=1 (shell or app/.env*). `vite build --mode mock` is allowed for demos.
  const env = { ...loadEnv(mode, here, 'VITE_'), ...process.env };
  if (command === 'build' && mode === 'production' && env.VITE_ORANGE_MOCK === '1') {
    throw new Error('VITE_ORANGE_MOCK=1 is set: refusing to build the production bundle with the mock backend.');
  }
  return {
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { '@locales': localesDir },
  },
  server: {
    host: '127.0.0.1',
    fs: { allow: [searchForWorkspaceRoot(process.cwd()), localesDir] },
    proxy: {
      '/api': {
        target: apiTarget,
        changeOrigin: true,
        // The server only accepts its own Origin (plan §5.17); present the proxied request as same-origin.
        configure: (proxy) => {
          proxy.on('proxyReq', (proxyReq) => {
            if (proxyReq.getHeader('origin')) proxyReq.setHeader('origin', apiTarget);
          });
        },
      },
    },
  },
  build: {
    outDir: 'dist',
    emptyOutDir: true,
    sourcemap: false,
    // The lazily loaded chat chunk (@ag-ui/client: rxjs, protobuf, zod) is ~350 kB minified.
    chunkSizeWarningLimit: 900,
  },
  test: {
    environment: 'jsdom',
    setupFiles: ['./src/test/setup.ts'],
    include: ['src/**/*.test.{ts,tsx}'],
    css: false,
    restoreMocks: true,
  },
  };
});
