#!/usr/bin/env bash
# Local gate: the same checks as CI (.github/workflows/ci.yml). Policy and details: docs/dev/CI.md.
#
#   scripts/check_all.sh               # Python gate + web gate (web skipped if web/node_modules is missing)
#   scripts/check_all.sh --no-web      # Python gate only
#   scripts/check_all.sh --web-only    # web gate only
#   scripts/check_all.sh --install     # run `pnpm install --frozen-lockfile` first (needs network)
#   scripts/check_all.sh --slow        # also run the slow tests (the nightly set: DBOS crash recovery ...)
#   scripts/check_all.sh --screens     # also the web layout screenshots (needs a browser: ORANGE_SCREENS_CHANNEL=chrome
#                                      #   or a one-time `pnpm --dir web --filter @orange/app exec playwright install chromium`)
#   scripts/check_all.sh --fail-fast   # stop at the first failing step
#
# Every step runs (unless --fail-fast); a summary is printed at the end. Exit 1 if any step failed.
# The script only checks: it never edits pyproject.toml, uv.lock or pnpm-lock.yaml.
set -uo pipefail

repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$repo_root" || exit 2

run_py=1
run_web=auto
install_web=0
slow=0
screens=0
fail_fast=0
for arg in "$@"; do
  case "$arg" in
    --no-web) run_web=0 ;;
    --web-only) run_py=0; run_web=1 ;;
    --install) install_web=1 ;;
    --slow) slow=1 ;;
    --screens) screens=1 ;;
    --fail-fast) fail_fast=1 ;;
    -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "check_all: unknown option $arg (see --help)" >&2; exit 2 ;;
  esac
done

passed=()
failed=()
skipped=()

summary() {
  echo
  echo "================ check_all summary ================"
  local item
  for item in ${passed[@]+"${passed[@]}"}; do echo "  PASS  $item"; done
  for item in ${skipped[@]+"${skipped[@]}"}; do echo "  SKIP  $item"; done
  for item in ${failed[@]+"${failed[@]}"}; do echo "  FAIL  $item"; done
  if [[ ${#failed[@]} -gt 0 ]]; then
    echo "Result: FAILED (${#failed[@]} step(s))"
    exit 1
  fi
  echo "Result: OK"
  exit 0
}

# step <name> <command...>
step() {
  local name="$1"
  shift
  echo
  echo "==> $name"
  local start=$SECONDS
  if "$@"; then
    passed+=("$name ($((SECONDS - start))s)")
  else
    local rc=$?
    failed+=("$name (exit $rc)")
    echo "!!! $name failed (exit $rc)" >&2
    if [[ $fail_fast -eq 1 ]]; then summary; fi
  fi
}

# Version hints: CI pins exact uv / Node versions in .github/workflows/ci.yml.
ci_file="$repo_root/.github/workflows/ci.yml"
pinned() { [[ -f "$ci_file" ]] && sed -n "s/^ *$1: *\"\{0,1\}\([0-9.]*\)\"\{0,1\}.*/\1/p" "$ci_file" | head -n 1; }

# ------------------------------------------------------------------------------------------ Python
if [[ $run_py -eq 1 ]]; then
  if ! command -v uv >/dev/null 2>&1; then
    echo "check_all: uv is required (https://docs.astral.sh/uv/)" >&2
    exit 2
  fi
  uv_local="$(uv --version | awk '{print $2}')"
  uv_ci="$(pinned UV_VERSION || true)"
  echo "uv $uv_local (CI pins ${uv_ci:-?})"
  if [[ -n "$uv_ci" && "$uv_local" != "$uv_ci" ]]; then
    echo "note: local uv differs from the CI pin; results should match, but use $uv_ci if they do not"
  fi

  # shellcheck disable=SC2329  # invoked through step()
  lock_check() { uv lock --check; }
  # shellcheck disable=SC2329
  sync_check() {
    uv sync --all-packages --frozen --check || {
      echo "hint: the venv does not match uv.lock; run: uv sync --all-packages --frozen" >&2
      return 1
    }
  }
  # shellcheck disable=SC2329
  self_tests() {
    uv run --frozen python scripts/check_licenses.py --self-test &&
      uv run --frozen python .github/scripts/eval_gate.py --self-test
  }
  if [[ $slow -eq 1 ]]; then markers="not live"; else markers="not slow and not live"; fi

  step "uv lock is up to date (uv lock --check)" lock_check
  step "venv matches uv.lock (uv sync --frozen --check)" sync_check
  # plan §5.16 / §7: uv exclude-newer, uv.lock, component locks and pnpm minimumReleaseAge (offline)
  step "7-day rule for new package releases (scripts/check_release_age.py)" \
    uv run --frozen python scripts/check_release_age.py
  step "ruff check" uv run --frozen ruff check .
  step "import boundaries (lint-imports)" uv run --frozen lint-imports
  step "i18n catalogs (orange_core.i18n.check --error-codes)" \
    uv run --frozen python -m orange_core.i18n.check --error-codes
  step "hard-coded UI strings (scripts/check_ui_strings.py)" \
    uv run --frozen python scripts/check_ui_strings.py
  step "built-in venue profiles match SHA256SUMS.json" \
    uv run --frozen python -m orange_core.venues.manifest --check
  # lists expired / soon-expiring venue-profile fields (plan §5.21); never fails the gate
  step "venue profile expiry (listing only)" uv run --frozen python -m orange_core.venues.expiry
  step "gate self-tests (license policy table, eval-gate decision)" self_tests
  # Lock-only packages (Windows-only, Python-3.11-only) are judged from PyPI; offline they are listed as not checked.
  step "licenses: python + vendored (scripts/check_licenses.py)" \
    uv run --frozen python scripts/check_licenses.py --only python
  step "pytest -m '$markers'" uv run --frozen pytest -m "$markers" -q
fi

# ------------------------------------------------------------------------------------------ Web
web_dir="$repo_root/web"
if [[ "$run_web" != "0" ]]; then
  web_problem=""
  if ! command -v pnpm >/dev/null 2>&1; then
    web_problem="pnpm not found"
  elif [[ $install_web -eq 0 && ! -d "$web_dir/node_modules" ]]; then
    web_problem="web/node_modules missing (run: pnpm --dir web install --frozen-lockfile, or pass --install)"
  fi

  if [[ -n "$web_problem" ]]; then
    if [[ "$run_web" == "1" ]]; then
      failed+=("web gate ($web_problem)")
    else
      skipped+=("web gate: $web_problem")
    fi
  else
    node_ci="$(pinned NODE_VERSION || true)"
    echo
    echo "node $(node --version 2>/dev/null || echo '?') / pnpm $(pnpm --version) (CI pins node ${node_ci:-?}; pnpm from web/package.json packageManager)"

    # shellcheck disable=SC2329  # invoked through step()
    web_build() {
      # Never ship the in-browser mock backend or the pseudo-locale (same guard as scripts/build_web.sh).
      env -u VITE_ORANGE_MOCK -u VITE_ORANGE_PSEUDO pnpm --dir "$web_dir" build || return 1
      if grep -rqsE "createMockBackend|orange\.mock|en-XA" "$web_dir/app/dist"; then
        echo "web build contains the mock backend or the pseudo-locale" >&2
        return 1
      fi
    }

    if [[ $install_web -eq 1 ]]; then
      step "web: pnpm install --frozen-lockfile" pnpm --dir "$web_dir" install --frozen-lockfile
    fi
    step "web: typecheck" pnpm --dir "$web_dir" typecheck
    step "web: lint" pnpm --dir "$web_dir" lint
    step "web: test" pnpm --dir "$web_dir" test
    step "web: build (no mock backend)" web_build
    if command -v uv >/dev/null 2>&1; then
      step "licenses: web (scripts/check_licenses.py)" \
        uv run --frozen python scripts/check_licenses.py --only web
    else
      step "licenses: web (scripts/check_licenses.py)" python3 scripts/check_licenses.py --only web
    fi
    # Opt-in layout screenshots (plan §5.13): not part of the default gate; needs a browser.
    if [[ $screens -eq 1 ]]; then
      step "web: layout screenshots (pseudo-locale + zh-CN)" pnpm --dir "$web_dir" screens
    fi
  fi
fi

summary
