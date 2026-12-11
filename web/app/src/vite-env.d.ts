/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** `1` → the in-browser mock backend (`pnpm dev:mock`); never shipped in a production build. */
  readonly VITE_ORANGE_MOCK?: string;
  /** `1` → the run-time pseudo-locale `en-XA` exists (layout screenshots); never in production. */
  readonly VITE_ORANGE_PSEUDO?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
