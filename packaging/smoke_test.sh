#!/usr/bin/env bash
# Smoke-test built Orange wheels as an installed uv tool, outside the repository (packaging/README.md).
#
#   packaging/smoke_test.sh [WHEELS_DIR]     # default: dist/ (made by scripts/build_release.sh)
#   KEEP_SMOKE=1 packaging/smoke_test.sh     # keep the sandbox folder afterwards
#   ORANGE_SMOKE_DIR=/some/empty/dir packaging/smoke_test.sh
#
# Everything happens in a sandbox: UV_TOOL_DIR / UV_TOOL_BIN_DIR / ORANGE_HOME / the workspace are
# temporary folders, ORANGE_RUNTIME=demo (scripted models, offline literature: no API keys, no LLM
# calls) and ORANGE_SECRETS_BACKEND=memory (the system keyring is never touched). The server the CLI
# starts is stopped on exit. The real ~/.orange and your own uv tools are not used.
#
# Checks: orange --version; bundled content is found inside the installed package (orange_core/_content);
# init, doctor, direction set/show/scan/select, a one-round demo exploration, point list, the report,
# and that the server serves the built web UI.
set -euo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
wheels="${1:-$repo_root/dist}"
[[ -d "$wheels" ]] || { echo "smoke_test: no folder $wheels (run scripts/build_release.sh)" >&2; exit 2; }
wheels="$(cd "$wheels" && pwd)"
[[ -f "$wheels/constraints.txt" ]] || { echo "smoke_test: $wheels/constraints.txt missing" >&2; exit 2; }
cli_wheel="$(find "$wheels" -maxdepth 1 -name 'orange_cli-*-py3-none-any.whl' | head -n 1)"
[[ -n "$cli_wheel" ]] || { echo "smoke_test: no orange_cli wheel in $wheels" >&2; exit 2; }
version="$(basename "$cli_wheel")"
version="${version#orange_cli-}"
version="${version%%-*}"
python_version="$(cat "$repo_root/.python-version" 2>/dev/null || echo 3.12)"

sandbox="${ORANGE_SMOKE_DIR:-$(mktemp -d "${TMPDIR:-/tmp}/orange-smoke.XXXXXX")}"
mkdir -p "$sandbox"
# physical path: on macOS $TMPDIR is under /var, a link to /private/var, and Python reports the latter
sandbox="$(cd "$sandbox" && pwd -P)"
case "$sandbox/" in
  "$repo_root"/*) echo "smoke_test: the sandbox must be outside the repository" >&2; exit 2 ;;
esac

export UV_TOOL_DIR="$sandbox/tool/tools"
export UV_TOOL_BIN_DIR="$sandbox/tool/bin"
export ORANGE_HOME="$sandbox/home"
export ORANGE_RUNTIME=demo
export ORANGE_SECRETS_BACKEND=memory
export ORANGE_LOCALE=en
unset ORANGE_CONTENT_ROOT VIRTUAL_ENV
export PATH="$UV_TOOL_BIN_DIR:$PATH"
workspace="$sandbox/ws"
mkdir -p "$workspace" "$ORANGE_HOME"

status=1
cleanup() {
  if [[ -x "$UV_TOOL_BIN_DIR/orange" ]]; then
    "$UV_TOOL_BIN_DIR/orange" server stop >/dev/null 2>&1 || "$UV_TOOL_BIN_DIR/orange" server stop --force >/dev/null 2>&1 || true
  fi
  if [[ "$status" == "0" && "${KEEP_SMOKE:-0}" != "1" ]]; then
    rm -rf "$sandbox"
  else
    echo "smoke_test: sandbox kept at $sandbox"
  fi
}
trap cleanup EXIT

say() { printf '\n--> %s\n' "$*"; }
fail() { echo "smoke_test: FAILED: $*" >&2; exit 1; }

# with_timeout SECONDS COMMAND... : run COMMAND, kill it after SECONDS (portable; no coreutils timeout).
with_timeout() {
  local secs="$1"
  shift
  "$@" &
  local pid=$!
  (sleep "$secs" && kill -TERM "$pid" 2>/dev/null) &
  local watcher=$!
  local rc=0
  wait "$pid" || rc=$?
  kill "$watcher" 2>/dev/null || true
  wait "$watcher" 2>/dev/null || true
  return "$rc"
}

say "uv tool install orange-cli $version from $wheels (sandbox: $sandbox)"
# Same command as packaging/install.sh: the five Orange wheels by path (never looked up on an index)
# and every third-party package pinned by constraints.txt (uv.lock).
with_args=()
for pkg in core capabilities runtime server; do
  wheel="$wheels/orange_${pkg}-${version}-py3-none-any.whl"
  [[ -f "$wheel" ]] || fail "missing $wheel"
  with_args+=(--with "$wheel")
done
uv tool install --quiet --python "$python_version" -c "$wheels/constraints.txt" "${with_args[@]}" "$cli_wheel"
[[ -x "$UV_TOOL_BIN_DIR/orange" ]] || fail "the orange executable was not installed"

cd "$workspace"

say "orange --version"
got="$(orange --version)"
echo "$got"
[[ "$got" == *"$version"* ]] || fail "expected version $version, got: $got"

say "bundled content comes from the installed package"
content="$("$UV_TOOL_DIR/orange-cli/bin/python" -c 'import orange_core.resources as r; print(r.content_root())')"
echo "$content"
[[ "$content" == "$UV_TOOL_DIR"/*/orange_core/_content ]] || fail "content root is not inside the tool environment"
web_root="$("$UV_TOOL_DIR/orange-cli/bin/python" -c 'import orange_server.settings as s; print(s.default_web_root())')"
[[ -f "$web_root/index.html" ]] || fail "the installed orange-server has no web UI ($web_root/index.html)"

say "orange init"
orange init --name smoke
[[ -f "$workspace/orange.toml" ]] || fail "orange.toml was not created"

say "orange doctor"
orange doctor

say "orange direction set / show"
direction="Robust retrieval-augmented generation for low-resource scientific domains"
orange direction set "$direction"
orange --json direction show | grep -q "low-resource scientific" || fail "direction show does not return the text"

say "orange direction scan (demo)"
# `direction set` started an `analyze` job of its own, so the scan is not always J0001
scan_job="$(orange --json direction scan | "$UV_TOOL_DIR/orange-cli/bin/python" -c 'import json, sys; print(json.load(sys.stdin)["id"])')"
echo "scan job: $scan_job"
with_timeout 120 orange explore status --job "$scan_job" --follow >/dev/null || fail "the scan job $scan_job did not finish"
orange direction show

say "orange direction select 1"
orange direction select 1

say "orange explore start (one demo round)"
orange explore start --hours 0.1 --max-rounds 1 --budget 5 --depth quick
with_timeout 300 orange explore status --follow || fail "the exploration did not finish"
orange point list
report="$(orange explore report)"
printf '%s\n' "$report" | head -n 12
[[ "$report" == *"[DEMO]"* ]] || fail "the exploration report has no demo points"

say "web UI is served"
orange web --no-open
port="$("$UV_TOOL_DIR/orange-cli/bin/python" -c 'import json, os, sys; print(json.load(open(os.path.join(sys.argv[1], "server.json")))["port"])' "$ORANGE_HOME")"
page="$(curl -fsS "http://127.0.0.1:$port/")" || fail "GET / failed"
[[ "$page" == *'<div id="root">'* ]] || fail "GET / did not return the built web UI"

say "orange server stop"
orange server stop

status=0
echo
echo "smoke_test: OK (orange-cli $version installed from $wheels)"
