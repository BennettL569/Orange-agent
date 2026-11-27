#!/usr/bin/env bash
# Build the Orange web UI and copy it into the server package, which serves it at "/".
#
#   scripts/build_web.sh            # install (frozen lockfile if present), build, copy
#   SKIP_INSTALL=1 scripts/build_web.sh
#
# Output: packages/orange-server/src/orange_server/static/ (index.html + assets/), replacing any
# previous build. The .gitkeep placeholder is preserved; built files are not meant to be committed.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
web_dir="$repo_root/web"
dist_dir="$web_dir/app/dist"
static_dir="$repo_root/packages/orange-server/src/orange_server/static"

command -v pnpm >/dev/null 2>&1 || { echo "build_web: pnpm is required (https://pnpm.io)" >&2; exit 1; }

if [[ "${SKIP_INSTALL:-0}" != "1" ]]; then
  if [[ -f "$web_dir/pnpm-lock.yaml" ]]; then
    pnpm --dir "$web_dir" install --frozen-lockfile
  else
    pnpm --dir "$web_dir" install
  fi
fi

# Never ship the in-browser mock backend: ignore VITE_ORANGE_MOCK from the shell (vite.config.ts
# also refuses a mock production build, including one requested through app/.env*).
env -u VITE_ORANGE_MOCK pnpm --dir "$web_dir" build

if grep -rqsE "createMockBackend|orange\.mock" "$dist_dir"; then
  echo "build_web: the build contains the mock backend; refusing to copy it" >&2
  exit 1
fi

[[ -f "$dist_dir/index.html" ]] || { echo "build_web: $dist_dir/index.html missing after build" >&2; exit 1; }

mkdir -p "$static_dir"
# Remove the previous build but keep the placeholder.
find "$static_dir" -mindepth 1 ! -name '.gitkeep' -exec rm -rf {} +
cp -R "$dist_dir"/. "$static_dir"/
touch "$static_dir/.gitkeep"

echo "build_web: copied $(find "$static_dir" -type f ! -name '.gitkeep' | wc -l | tr -d ' ') files to ${static_dir#"$repo_root"/}"
