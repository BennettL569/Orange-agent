# Orange web UI

React 19 + Vite 8 + TypeScript 5.9 (pinned) + react-router 8 + react-intl + TanStack Query + Tailwind 4.
pnpm workspace with two packages:

- `sdk/` — `@orange/sdk`: API types (`src/types.ts`, hand-written against the core Pydantic models; request
  bodies are checked against `src/generated.ts`, generated from the server's `openapi.json` with openapi-typescript
  by `pnpm --dir web/sdk gen:types` — `pnpm typecheck` regenerates it — see `src/contract.ts`; `test/contract.test.ts`
  checks that every endpoint the client calls exists in `openapi.json`), fetch client (`src/client.ts`), defensive payload normalisation
  (`src/normalize.ts`: core `PointSummary` rows → `PointRow`, legacy shapes never crash a page) and SSE
  subscription with seq-gap detection (`src/sse.ts`).
- `app/` — `@orange/app`: the single-page app served by orange-server at `/`.

```sh
pnpm --dir web install         # pnpm 12.18.0 (packageManager), Node ^22.22.2 or >=24.15.0
pnpm --dir web dev:mock        # no server needed: in-browser mock backend (VITE_ORANGE_MOCK=1)
ORANGE_API=http://127.0.0.1:<port> pnpm --dir web dev   # against a running `orange serve`
pnpm --dir web typecheck && pnpm --dir web test && pnpm --dir web lint
pnpm --dir web build           # -> web/app/dist (refuses VITE_ORANGE_MOCK=1: the mock is never shipped)
scripts/build_web.sh           # build + copy into packages/orange-server/src/orange_server/static/
```

With a real server, open the link printed by `orange web` (`/?code=…`) so the page can exchange the
one-time code for its session cookie. The server must serve `index.html` for every non-`/api` path
(client-side routing under `/w/<workspace id>/…`).

Message catalogs are read at build time from `content/locales/<locale>/*.json`; web strings live in
`web.json`. Domain keys the UI relies on are listed in `I18N_KEYS_USED.md`. The mock fixtures in
`app/src/mocks/` are shared by `pnpm dev:mock` and the tests.
