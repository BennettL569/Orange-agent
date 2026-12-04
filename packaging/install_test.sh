#!/usr/bin/env bash
# Installation test of plan §5.16 / M0 P1-7: install like a new user, time it, measure the core size.
#
#   packaging/install_test.sh --dist DIR [options]
#
#   --dist DIR             release files made by scripts/build_release.sh (wheels, requirements.txt,
#                          install.sh, SHA256SUMS)
#   --installer FILE       install.sh to run (default: the one next to this script)
#   --root DIR             empty folder for the test (default: a new temporary folder); it holds the fake
#                          home folder, whose name has Chinese characters and a space
#   --out DIR              where report.json, report.md and the logs go (default: ROOT/report)
#   --mirror cn            install through the mainland-China mirrors (install.sh --mirror cn)
#   --python managed|any   managed (default): uv must download its own Python into ~/.orange/runtime/python
#                          (a fresh machine has no Python 3.12); any: uv may use a Python 3.12 that is
#                          already installed
#   --lang zh|en           language of the installer and of Orange (default: zh)
#   --max-seconds N        limit from the start of install.sh to the end of `orange init` (default 600)
#   --time-gate fail|warn  what exceeding --max-seconds does (default: fail)
#   --keep                 keep the test folder (default: removed when every step passed)
#
# What it does, in a clean environment (HOME = the fake home, no UV_*/XDG_*/ORANGE_* variables, no uv on
# PATH, ORANGE_RUNTIME=demo, ORANGE_SECRETS_BACKEND=memory: no API keys, no LLM calls, no keyring):
#   1. sh install.sh --source DIST (timed): downloads the pinned uv and Python, installs Orange into
#      ~/.orange/runtime/env with every package checked against its sha256, links ~/.local/bin/orange;
#   2. orange --version, then `orange init` in a folder with a Chinese name and a space (timed);
#   3. orange doctor; a demo session: direction set / scan / select, a one-round exploration, the report,
#      the web UI; the update commands against a local release list that offers DIST as 99.0.0:
#      orange self check, orange self update --dry-run (must repeat the remembered mirror settings),
#      orange self backup;
#   4. the installed size (packaging/measure_install.py) right after the installation and after the demo
#      session (Python writes bytecode caches on first use); reported only, there is no size limit;
#   5. report.json + report.md (also appended to $GITHUB_STEP_SUMMARY when set).
# Exit status: 0 when every step passed and the time limit held, 1 otherwise. Nothing outside ROOT is touched,
# except the network downloads of uv, Python and the third-party packages.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
installer="$script_dir/install.sh"
measure="$script_dir/measure_install.py"
dist=""
root=""
out=""
mirror=""
python_mode="managed"
lang="zh"
max_seconds=600
time_gate="fail"
keep=0

need_value() { [[ $# -ge 2 && -n "$2" ]] || { echo "install_test: $1 needs a value" >&2; exit 2; }; }
while [[ $# -gt 0 ]]; do
  case "$1" in
    --dist) need_value "$@"; dist="$2"; shift ;;
    --installer) need_value "$@"; installer="$2"; shift ;;
    --root) need_value "$@"; root="$2"; shift ;;
    --out) need_value "$@"; out="$2"; shift ;;
    --mirror) need_value "$@"; mirror="$2"; shift ;;
    --python) need_value "$@"; python_mode="$2"; shift ;;
    --lang) need_value "$@"; lang="$2"; shift ;;
    --max-seconds) need_value "$@"; max_seconds="$2"; shift ;;
    --time-gate) need_value "$@"; time_gate="$2"; shift ;;
    --keep) keep=1 ;;
    -h | --help) sed -n '2,34p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) echo "install_test: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
[[ -n "$dist" && -d "$dist" ]] || { echo "install_test: --dist DIR is required (scripts/build_release.sh)" >&2; exit 2; }
[[ -f "$installer" ]] || { echo "install_test: installer $installer not found" >&2; exit 2; }
[[ -f "$measure" ]] || { echo "install_test: $measure not found" >&2; exit 2; }
case "$python_mode" in managed | any) ;; *) echo "install_test: --python managed|any" >&2; exit 2 ;; esac
case "$time_gate" in fail | warn) ;; *) echo "install_test: --time-gate fail|warn" >&2; exit 2 ;; esac
case "$max_seconds" in "" | *[!0-9]*) echo "install_test: --max-seconds must be a whole number" >&2; exit 2 ;; esac
dist="$(cd "$dist" && pwd)"
installer="$(cd "$(dirname "$installer")" && pwd)/$(basename "$installer")"

created_root=0
if [[ -z "$root" ]]; then
  root="$(mktemp -d "${TMPDIR:-/tmp}/orange-install-test.XXXXXX")"
  created_root=1
fi
mkdir -p "$root"
root="$(cd "$root" && pwd)"
out="${out:-$root/report}"
mkdir -p "$out/logs"
out="$(cd "$out" && pwd)"

# ------------------------------------------------------------------------------- clean environment
# A user name with Chinese characters and a space; everything uv and Orange write goes below it.
fake_home="$root/测试用户 张三"
workspace="$fake_home/我的 研究/检索增强生成"
mkdir -p "$fake_home"
for var in $(env | sed -n 's/^\(UV_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(XDG_[A-Za-z0-9_]*\)=.*/\1/p; s/^\(ORANGE_[A-Za-z0-9_]*\)=.*/\1/p'); do
  unset "$var"
done
unset VIRTUAL_ENV PYTHONPATH PYTHONHOME CONDA_PREFIX PIP_INDEX_URL PIP_EXTRA_INDEX_URL 2>/dev/null || true
export HOME="$fake_home"
export ORANGE_RUNTIME=demo
export ORANGE_SECRETS_BACKEND=memory
export PYTHONUTF8=1
if [[ "$lang" == zh ]]; then export ORANGE_LOCALE=zh-CN; else export ORANGE_LOCALE=en; fi
# managed: install.sh's own default (only-managed, into ~/.orange/runtime/python); any: an installed
# Python 3.12 may be used (uv still downloads one when there is none)
if [[ "$python_mode" == managed ]]; then export UV_PYTHON_PREFERENCE=only-managed; else export UV_PYTHON_PREFERENCE=managed; fi
# Python needs a UTF-8 locale for the Chinese paths in some older setups; keep the user's one if it is UTF-8.
case "${LC_ALL:-${LC_CTYPE:-${LANG:-}}}" in
  *[Uu][Tt][Ff]-8 | *[Uu][Tt][Ff]8) ;;
  *) if [[ "$(uname -s)" == Darwin ]]; then export LC_ALL=en_US.UTF-8; else export LC_ALL=C.UTF-8; fi ;;
esac
# No uv on PATH, so the installer downloads its pinned uv as on a fresh machine.
clean_path=""
removed_path=""
IFS=: read -r -a path_parts <<<"$PATH"
for p in "${path_parts[@]}"; do
  [[ -n "$p" && -d "$p" ]] || continue
  if [[ -x "$p/uv" || -x "$p/uvx" ]]; then
    removed_path="${removed_path:+$removed_path:}$p"
    continue
  fi
  clean_path="${clean_path:+$clean_path:}$p"
done
case ":$removed_path:" in
  *:/bin:* | *:/usr/bin:*)
    echo "install_test: uv is installed in a system folder ($removed_path), which cannot be left off PATH;" \
      "run the test on a machine or in a container without a system uv" >&2
    exit 2
    ;;
esac
bin_dir="$fake_home/.local/bin"
export PATH="$bin_dir:$clean_path"

# ------------------------------------------------------------------------------------------ helpers
steps_file="$out/steps.tsv"
: >"$steps_file"
failed_steps=""
say() { printf '\n--> %s\n' "$*"; }
annotate() { # annotate error|warning TITLE MESSAGE
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then echo "::$1 title=$2::$3"; else echo "install_test: $1: $2: $3" >&2; fi
}

# descendants PID : the PIDs of every process below PID (children, grandchildren, …), from one `ps` snapshot.
descendants() {
  ps -A -o pid= -o ppid= 2>/dev/null | awk -v root="$1" '
    { parent[$1] = $2 }
    END {
      found[root] = 1
      do {
        added = 0
        for (p in parent) if (!(p in found) && (parent[p] in found)) { found[p] = 1; added = 1; print p }
      } while (added)
    }' || true
}

# with_timeout SECONDS COMMAND... : run COMMAND (a program or a shell function), stop it after SECONDS
# (portable; no coreutils timeout). On timeout the whole process tree below COMMAND is stopped too: a
# child left running (uv under install.sh, orange under a step function) would keep the output pipe open,
# and `| tee` (so the step) would wait for it however long it takes. The watcher writes nowhere and takes
# its sleep down with it, for the same reason. COMMAND runs with `set -e` (a shell function stops at its
# first failing command) and with stdin from /dev/null (a test never waits for input).
with_timeout() {
  local secs="$1"
  shift
  (
    set -e
    "$@"
  ) </dev/null &
  local pid=$!
  (
    sleeper=""
    trap 'kill "$sleeper" 2>/dev/null; exit 0' TERM
    sleep "$secs" &
    sleeper=$!
    wait "$sleeper"
    victims="$(descendants "$pid")"
    # shellcheck disable=SC2086 # a list of PIDs
    kill -TERM "$pid" $victims 2>/dev/null
  ) </dev/null >/dev/null 2>&1 &
  local watcher=$!
  local rc=0
  wait "$pid" || rc=$?
  kill -TERM "$watcher" 2>/dev/null || true
  wait "$watcher" 2>/dev/null || true
  return "$rc"
}

now() { date +%s; }

# step ID TIMEOUT COMMAND... : run a step, log it to logs/ID.log, record "ID<TAB>status<TAB>seconds".
# Always returns 0; the command's exit status is in $step_rc. Never call it as `step … || …` or `if step …`:
# bash ignores `set -e` in everything a command run in such a context calls, so a failing command in the
# middle of a step function (demo, web_ui, …) would go unnoticed and the step would count as passed.
step_rc=0
step() {
  local id="$1" secs="$2"
  shift 2
  say "$id"
  local t0
  t0="$(now)"
  set +e
  with_timeout "$secs" "$@" 2>&1 | tee "$out/logs/$id.log"
  step_rc="${PIPESTATUS[0]}"
  set -e
  local took=$(($(now) - t0))
  if [[ "$step_rc" == 0 ]]; then
    printf '%s\tok\t%s\n' "$id" "$took" >>"$steps_file"
  else
    printf '%s\tfail\t%s\n' "$id" "$took" >>"$steps_file"
    failed_steps="${failed_steps:+$failed_steps }$id"
    annotate error "install test: $id" "step failed (exit $step_rc) after ${took}s; see logs/$id.log"
  fi
  return 0
}

# json_id : the "id" of the JSON object on stdin (`orange --json … start` prints the new job)
json_id() { "$env_python" -I -c 'import json, sys; print(json.load(sys.stdin)["id"])'; }

json_str() { printf '"%s"' "$(printf '%s' "$1" | sed 's/\\/\\\\/g; s/"/\\"/g' | tr -d '\n\r\t')"; }

uv_bin="$fake_home/.orange/runtime/bin/uv"
env_dir="$fake_home/.orange/runtime/env"
env_python=""
orange_server_started=0
cleanup() {
  local rc=$?
  if [[ -x "$bin_dir/orange" && "$orange_server_started" == 1 ]]; then
    (cd "$fake_home" && "$bin_dir/orange" server stop >/dev/null 2>&1) ||
      (cd "$fake_home" && "$bin_dir/orange" server stop --force >/dev/null 2>&1) || true
  fi
  if [[ "$rc" == 0 && "$keep" == 0 ]]; then
    # the installation (uv, Python, Orange's environment, caches) goes; the report stays
    chmod -R u+w "$fake_home" 2>/dev/null || true
    rm -rf "$fake_home"
    if [[ "$created_root" == 1 ]]; then
      case "$out/" in "$root"/*) ;; *) rm -rf "$root" ;; esac
    fi
  else
    echo "install_test: test folder kept at $root"
  fi
}
trap cleanup EXIT

os="$(uname -s)"
arch="$(uname -m)"
os_pretty="$os"
if [[ -r /etc/os-release ]]; then
  # shellcheck disable=SC1091 # system file
  os_pretty="$(. /etc/os-release && printf '%s' "${PRETTY_NAME:-$os}")"
elif [[ "$os" == Darwin ]]; then
  os_pretty="macOS $(sw_vers -productVersion 2>/dev/null || echo '?')"
fi
wsl=""
if grep -qi microsoft /proc/version 2>/dev/null; then
  # WSL2 kernels are called "…-microsoft-standard-WSL2"; WSL1 reports a "Microsoft" kernel string
  if grep -qi "WSL2" /proc/version 2>/dev/null; then wsl="WSL2"; else wsl="WSL1"; fi
fi
echo "install_test: $os_pretty ($arch${wsl:+, $wsl}); HOME=$HOME"
echo "install_test: workspace folder: $workspace"
[[ -z "$removed_path" ]] || echo "install_test: removed from PATH (they hold a uv): $removed_path"

# ------------------------------------------------------------------------------------- 1. install
install_args=(--source "$dist" --lang "$lang")
[[ -z "$mirror" ]] || install_args+=(--mirror "$mirror")
t_start="$(now)"
install_ok=1
step install "$max_seconds" sh "$installer" "${install_args[@]}"
[[ "$step_rc" == 0 ]] || install_ok=0
t_installed="$(now)"
install_s=$((t_installed - t_start))

uv_source="none"
if [[ -x "$uv_bin" ]]; then uv_source="downloaded by install.sh"; fi
init_s=""
total_s=""
if [[ "$install_ok" == 1 ]]; then
  if [[ ! -x "$bin_dir/orange" ]]; then
    annotate error "install test" "install.sh succeeded but $bin_dir/orange is missing"
    failed_steps="${failed_steps:+$failed_steps }orange_on_path"
    install_ok=0
  elif [[ "$(readlink "$bin_dir/orange")" != "$env_dir/bin/orange" ]]; then
    annotate error "install test" "$bin_dir/orange does not point at $env_dir/bin/orange"
    failed_steps="${failed_steps:+$failed_steps }orange_link"
    install_ok=0
  fi
fi

uv_cmd=("$uv_bin")
if [[ ! -x "$uv_bin" ]]; then uv_cmd=(false); fi
cache_dir="$("${uv_cmd[@]}" --color never cache dir 2>/dev/null || echo "")"
if [[ -x "$env_dir/bin/python" ]]; then env_python="$env_dir/bin/python"; fi

measure_now() { # measure_now LABEL
  [[ -n "$env_python" ]] || return 0
  local args=(--env "$env_dir" --runtime "$fake_home/.orange/runtime" --json "$out/size-$1.json"
    --markdown "$out/size-$1.md")
  [[ -z "$cache_dir" ]] || args+=(--cache "$cache_dir")
  step "size_$1" 300 "$env_python" -I "$measure" "${args[@]}"
}

if [[ "$install_ok" == 1 ]]; then
  measure_now installed
  home_private() { # plan §5.17: Orange home (server.json with the token) is 0700
    if [[ -n "$(find "$fake_home/.orange" -maxdepth 0 -perm 700)" ]]; then
      echo "$fake_home/.orange is private (mode 0700)"
    else
      echo "Orange home is not private (expected mode 0700)" >&2
      return 1
    fi
  }
  step home_private 30 home_private
  # ------------------------------------------------------------------------- 2. version and init
  step version 60 orange --version
  mkdir -p "$workspace"
  cd "$workspace"
  t_init0="$(now)"
  step init 300 orange init --name "演示课题"
  if [[ "$step_rc" == 0 ]]; then
    init_s=$(($(now) - t_init0))
    total_s=$((install_s + init_s))
    [[ -f "$workspace/orange.toml" ]] || { annotate error "install test: init" "orange.toml missing"; failed_steps="${failed_steps:+$failed_steps }init_toml"; }
  fi

  # ------------------------------------------------------------------- 3. doctor and demo session
  orange_server_started=1
  step doctor 180 orange doctor
  demo() {
    # `direction set` starts an `analyze` job of its own, so the scan is not always J0001: wait for the
    # jobs by the ids the server returns
    local scan_job explore_job report
    orange direction set "面向小语种科学文献的检索增强生成"
    scan_job="$(orange --json direction scan | json_id)"
    echo "scan job: $scan_job"
    with_timeout 120 orange explore status --job "$scan_job" --follow >/dev/null
    orange direction select 1
    explore_job="$(orange --json explore start --hours 0.1 --max-rounds 1 --budget 5 --depth quick | json_id)"
    echo "exploration job: $explore_job"
    with_timeout 300 orange explore status --job "$explore_job" --follow >/dev/null
    orange point list
    report="$(orange explore report "$explore_job")"
    sed -n '1,12p' <<<"$report"
    [[ "$report" == *"[DEMO]"* ]] || { echo "the exploration report has no demo points" >&2; return 1; }
  }
  step demo 600 demo
  web_ui() {
    orange web --no-open
    local port page
    port="$("$env_python" -I -c 'import json, os, sys; print(json.load(open(os.path.join(sys.argv[1], "server.json")))["port"])' "$fake_home/.orange")"
    page="$(curl -fsS "http://127.0.0.1:$port/")"
    [[ "$page" == *'<div id="root">'* ]] || { echo "GET / did not return the built web UI" >&2; return 1; }
    echo "web UI served at http://127.0.0.1:$port/"
  }
  step web 120 web_ui
  self_update() {
    # a local release list that offers the tested release files as 99.0.0 (nothing is downloaded or installed)
    local feed="$root/release-feed.json" text
    printf '[{"tag_name": "v99.0.0", "prerelease": false, "published_at": "2026-12-01T00:00:00Z", "assets": [%s, %s]}]\n' \
      "{\"name\": \"SHA256SUMS\", \"browser_download_url\": $(json_str "$dist/SHA256SUMS")}" \
      "{\"name\": \"install.sh\", \"browser_download_url\": $(json_str "$dist/install.sh")}" >"$feed"
    export ORANGE_UPDATE_FEED="$feed"
    text="$(orange self check)"
    printf '%s\n' "$text"
    [[ "$text" == *"99.0.0"* ]] || { echo "orange self check does not offer 99.0.0" >&2; return 1; }
    text="$(orange self update --dry-run)"
    printf '%s\n' "$text"
    [[ "$text" == *"--source $dist"* ]] || { echo "orange self update does not run the release's installer" >&2; return 1; }
    if [[ "$mirror" == cn ]]; then
      [[ "$text" == *"--mirror cn"* ]] || { echo "orange self update does not repeat --mirror cn" >&2; return 1; }
      grep -q '^mirror = "cn"$' "$fake_home/.orange/runtime/install.toml" ||
        { echo "install.toml does not remember mirror = \"cn\"" >&2; return 1; }
    fi
    # a backup needs the server stopped (it writes the files being backed up)
    orange server stop >/dev/null 2>&1 || true
    orange self backup
    [[ -f "$(find "$fake_home/.orange/backups" -name manifest.json | head -n 1)" ]] ||
      { echo "orange self backup wrote no manifest.json" >&2; return 1; }
  }
  step self_update 120 self_update
  (cd "$fake_home" && orange server stop >/dev/null 2>&1) || true
  orange_server_started=0
  cd "$fake_home"
  measure_now used
fi

# ------------------------------------------------------------------------------------- 4. verdicts
size_field() { # size_field FILE KEY -> number (empty if unknown)
  [[ -f "$1" && -n "$env_python" ]] || return 0
  "$env_python" -I -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$1" "$2" 2>/dev/null || true
}
core_installed="$(size_field "$out/size-installed.json" core_mib)"
core_used="$(size_field "$out/size-used.json" core_mib)"
footprint_used="$(size_field "$out/size-used.json" footprint_mib)"
[[ -n "$footprint_used" ]] || footprint_used="$(size_field "$out/size-installed.json" footprint_mib)"

time_verdict="unknown"
if [[ -n "$total_s" ]]; then
  if ((total_s <= max_seconds)); then
    time_verdict="pass"
  else
    time_verdict="$time_gate"
    annotate "$([[ $time_gate == fail ]] && echo error || echo warning)" "install time (P1-7)" \
      "download to orange init took ${total_s}s, limit ${max_seconds}s"
  fi
fi

ok=1
[[ -z "$failed_steps" ]] || ok=0
[[ "$time_verdict" != fail && "$time_verdict" != unknown ]] || ok=0

uv_version="$("${uv_cmd[@]}" --color never --version 2>/dev/null || echo "?")"
orange_version="$(orange --version 2>/dev/null || echo "?")"
python_used=""
if [[ -n "$env_python" ]]; then
  python_used="$("$env_python" -I -c 'import sys, platform; print(platform.python_version(), sys.base_prefix)' 2>/dev/null || true)"
fi
steps_json=""
while IFS=$'\t' read -r id status secs; do
  steps_json="${steps_json:+$steps_json, }{\"id\": $(json_str "$id"), \"status\": $(json_str "$status"), \"seconds\": $secs}"
done <"$steps_file"
num_or_null() { if [[ -n "$1" ]]; then printf '%s' "$1"; else printf 'null'; fi; }
{
  printf '{\n'
  printf '  "ok": %s,\n' "$([[ $ok == 1 ]] && echo true || echo false)"
  printf '  "date": %s,\n' "$(json_str "$(date -u +%Y-%m-%dT%H:%M:%SZ)")"
  printf '  "os": %s, "arch": %s, "wsl": %s,\n' "$(json_str "$os_pretty")" "$(json_str "$arch")" "$(json_str "$wsl")"
  printf '  "home": %s,\n  "workspace": %s,\n' "$(json_str "$fake_home")" "$(json_str "$workspace")"
  printf '  "mirror": %s, "python_mode": %s, "lang": %s,\n' "$(json_str "${mirror:-none}")" "$(json_str "$python_mode")" "$(json_str "$lang")"
  printf '  "uv": %s, "uv_source": %s, "orange": %s, "python": %s,\n' "$(json_str "$uv_version")" \
    "$(json_str "$uv_source")" "$(json_str "$orange_version")" "$(json_str "$python_used")"
  printf '  "install_seconds": %s, "init_seconds": %s, "total_seconds": %s, "max_seconds": %s, "time_verdict": %s,\n' \
    "$install_s" "$(num_or_null "$init_s")" "$(num_or_null "$total_s")" "$max_seconds" "$(json_str "$time_verdict")"
  printf '  "core_mib_installed": %s, "core_mib_after_use": %s, "footprint_mib": %s,\n' \
    "$(num_or_null "$core_installed")" "$(num_or_null "$core_used")" "$(num_or_null "$footprint_used")"
  printf '  "failed_steps": %s,\n' "$(json_str "$failed_steps")"
  printf '  "steps": [%s]\n' "$steps_json"
  printf '}\n'
} >"$out/report.json"

{
  echo "## Installation test: $os_pretty ($arch${wsl:+, $wsl})"
  echo
  echo "| | |"
  echo "|---|---|"
  echo "| result | $([[ $ok == 1 ]] && echo "**passed**" || echo "**FAILED** ${failed_steps:+(steps: $failed_steps)}") |"
  echo "| home folder | \`$fake_home\` |"
  echo "| workspace | \`$workspace\` |"
  echo "| mirror | ${mirror:-none} |"
  echo "| uv | $uv_version ($uv_source) |"
  echo "| Python | ${python_used:-?} (mode: $python_mode) |"
  echo "| install.sh | ${install_s} s |"
  echo "| orange init | ${init_s:-?} s |"
  echo "| download → init | **${total_s:-?} s** (limit $max_seconds s, $time_verdict) |"
  echo "| core size after install | ${core_installed:-?} MiB |"
  echo "| core size after first use | **${core_used:-?} MiB** |"
  echo "| footprint incl. Python | ${footprint_used:-?} MiB |"
  echo
  echo "| step | status | seconds |"
  echo "|---|---|---|"
  while IFS=$'\t' read -r id status secs; do echo "| $id | $status | $secs |"; done <"$steps_file"
  echo
  if [[ -f "$out/size-used.md" ]]; then cat "$out/size-used.md"; elif [[ -f "$out/size-installed.md" ]]; then cat "$out/size-installed.md"; fi
} >"$out/report.md"

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then cat "$out/report.md" >>"$GITHUB_STEP_SUMMARY" 2>/dev/null || true; fi
echo
cat "$out/report.md"
echo
echo "install_test: report in $out"
[[ "$ok" == 1 ]]
