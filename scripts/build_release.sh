#!/usr/bin/env bash
# Build the Orange release artefacts (plan §5.16; details in packaging/README.md).
#
#   scripts/build_release.sh                # web UI (pnpm) -> five wheels -> requirements + checksums in dist/
#   scripts/build_release.sh --skip-web     # reuse the web build already in orange_server/static
#   scripts/build_release.sh --out DIR      # output folder (default: dist/)
#   scripts/build_release.sh --smoke        # then install the release with its install.sh into a throw-away
#                                           # home and run packaging/smoke_test.sh (demo mode)
#   SKIP_INSTALL=1 scripts/build_release.sh # passed on to scripts/build_web.sh (no pnpm install)
#
# Output (DIR):
#   orange_{core,capabilities,runtime,server,cli}-<version>-py3-none-any.whl
#   requirements.txt  every third-party package of uv.lock with its version and sha256 (install.sh installs
#                     them with `uv pip sync --require-hashes`, see packaging/README.md)
#   install.sh        packaging/install.sh, whose default version must be this release's version
#   SHA256SUMS        checksums of the files above (orange self update checks install.sh against it)
#
# Wheels only, no sdists: orange-core bundles ../../content (outside its package folder) through a
# hatch force-include, so a wheel rebuilt from an sdist would lose it (see packaging/README.md).
# Never edits pyproject.toml, uv.lock or the web lockfile.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root"

out="$repo_root/dist"
skip_web=0
smoke=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --skip-web) skip_web=1 ;;
    --smoke) smoke=1 ;;
    --out) [[ $# -ge 2 ]] || { echo "build_release: --out needs a folder" >&2; exit 2; }; out="$2"; shift ;;
    --out=*) out="${1#--out=}" ;;
    -h|--help) sed -n '2,21p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "build_release: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
mkdir -p "$out"
out="$(cd "$out" && pwd)"

command -v uv >/dev/null 2>&1 || { echo "build_release: uv is required (https://docs.astral.sh/uv/)" >&2; exit 1; }
# Python for the helper scripts (stdlib only); same minor version as the repository (.python-version).
py=(uv run --no-project --quiet --python "$(cat "$repo_root/.python-version")" python)

say() { printf '\n==> %s\n' "$*"; }

say "lock file matches the pyproject files"
uv lock --check

if [[ "$skip_web" == "1" ]]; then
  say "web UI: reusing the existing build (--skip-web)"
else
  say "web UI: scripts/build_web.sh"
  "$repo_root/scripts/build_web.sh"
fi
static_index="$repo_root/packages/orange-server/src/orange_server/static/index.html"
[[ -f "$static_index" ]] || {
  echo "build_release: ${static_index#"$repo_root"/} is missing; run scripts/build_web.sh (needs pnpm) first" >&2
  exit 1
}

version="$("${py[@]}" -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["project"]["version"])' \
  "$repo_root/packages/orange-cli/pyproject.toml")"
# The release ships its own installer, and `curl …/install.sh | sh` without --version installs its default.
# shellcheck disable=SC2016 # the pattern matches the literal text ${ORANGE_VERSION:-…} in install.sh
installer_version="$(sed -n 's/^ORANGE_VERSION="${ORANGE_VERSION:-\([^}]*\)}"$/\1/p' "$repo_root/packaging/install.sh")"
[[ "$installer_version" == "$version" ]] || {
  echo "build_release: packaging/install.sh installs ${installer_version:-?} by default, the packages are $version;" \
    "set ORANGE_VERSION in packaging/install.sh to $version" >&2
  exit 1
}

say "wheels -> ${out#"$repo_root"/}"
# Remove only what this script writes, so --out may point at a folder that holds other files.
rm -f "$out"/orange_*.whl "$out"/orange_*.tar.gz "$out/constraints.txt" "$out/requirements.txt" \
  "$out/install.sh" "$out/SHA256SUMS"
uv build --all-packages --wheel --out-dir "$out"

say "requirements.txt from uv.lock (versions and sha256)"
{
  echo "# Orange $version: every third-party package pinned by uv.lock, with its sha256 (scripts/build_release.sh)."
  echo "# install.sh installs them with uv pip sync --require-hashes; see packaging/README.md."
  uv export --frozen --no-dev --all-packages --no-emit-workspace --no-annotate --no-header \
    --format requirements-txt --quiet
} >"$out/requirements.txt"
if ! grep -q '^pydantic-ai-slim==' "$out/requirements.txt" || ! grep -q -- '--hash=sha256:' "$out/requirements.txt"; then
  echo "build_release: requirements.txt looks wrong (no pydantic-ai-slim pin or no hashes)" >&2
  exit 1
fi
if grep -Eq '^(orange-|-e |\./|/)' "$out/requirements.txt"; then
  echo "build_release: requirements.txt lists an Orange package or a local path; those come from the wheels" >&2
  exit 1
fi
cp "$repo_root/packaging/install.sh" "$out/install.sh"

say "checking the wheels"
"${py[@]}" "$repo_root/packaging/verify_wheels.py" "$out"

say "SHA256SUMS"
(
  cd "$out"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum orange_*.whl requirements.txt install.sh >SHA256SUMS
  else
    shasum -a 256 orange_*.whl requirements.txt install.sh >SHA256SUMS
  fi
  cat SHA256SUMS
)

if [[ "$smoke" == "1" ]]; then
  say "smoke test (install.sh into a sandboxed home, demo mode)"
  "$repo_root/packaging/smoke_test.sh" "$out"
fi

cat <<EOF

build_release: Orange $version is in ${out}
  Install locally:   sh "$out/install.sh" --source "$out" [--force]
  Smoke test:        packaging/smoke_test.sh "$out"
  Publish:           push the tag v$version: .github/workflows/release.yml builds these files again and makes a
                     draft GitHub release; publishing it is your decision (packaging/README.md §1.1).
                     By hand: gh release create v$version --draft --verify-tag ${out#"$repo_root"/}/*
EOF
