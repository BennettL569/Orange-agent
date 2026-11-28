#!/bin/sh
# Orange installer (plan §5.16). Documentation: packaging/README.md.
#
#   sh install.sh [--source SOURCE] [--version X.Y.Z] [--python 3.12] [--force] [--lang en|zh] [--dry-run]
#   curl -LsSf <where-you-host-it>/install.sh | sh -s -- --source <SOURCE>
#
# SOURCE (option --source or env ORANGE_SOURCE):
#   https://…/            a release: a URL folder holding SHA256SUMS, constraints.txt and the five wheels
#                         (default: the GitHub release v$ORANGE_VERSION of BennettL569/Orange-agent)
#   /path/to/dist         the same files in a local folder (made by scripts/build_release.sh)
#   /path/to/Orange-agent a source checkout: wheels are built from it with uv (no Node; the web UI is
#                         included only if scripts/build_web.sh was run in the checkout)
#   git+https://…[@ref]   a git repository; uv builds it (needs git; no web UI unless the ref contains a
#                         web build); third-party packages are limited to releases before $ORANGE_EXCLUDE_NEWER
#
# Steps: 1. use `uv` from PATH (>= $ORANGE_UV_MIN) or download the pinned uv $ORANGE_UV_VERSION, checksum-verified,
# into $ORANGE_HOME/runtime/bin (default ~/.orange/runtime/bin); 2. `uv tool install` Orange (command `orange`)
# with Python $ORANGE_PYTHON (uv downloads it if needed) and every third-party package pinned by uv.lock;
# 3. print the next steps. Release wheels are kept in $ORANGE_HOME/runtime/wheels/<version>/.
#
# It never updates anything by itself: no background job, no automatic upgrade. To upgrade, run it again
# with --force and the new --version / --source. Without --force an existing installation is left alone.
#
# Mirrors (users in mainland China), read by uv itself:
#   UV_DEFAULT_INDEX or UV_INDEX_URL   PyPI mirror, e.g. https://pypi.tuna.tsinghua.edu.cn/simple
#   UV_PYTHON_INSTALL_MIRROR           Python builds, e.g. https://registry.npmmirror.com/-/binary/python-build-standalone
#   ORANGE_UV_DOWNLOAD_URL             base URL holding <version>/uv-<target>.tar.gz(.sha256) (a GitHub-release mirror)
# Other settings: ORANGE_UV (a uv binary to use), ORANGE_HOME, ORANGE_VERSION, ORANGE_PYTHON, ORANGE_INSTALL_LANG.
set -eu

ORANGE_VERSION="${ORANGE_VERSION:-0.1.0}"
ORANGE_UV_VERSION="${ORANGE_UV_VERSION:-0.13.9}"
ORANGE_UV_MIN="${ORANGE_UV_MIN:-0.8.0}"
ORANGE_PYTHON="${ORANGE_PYTHON:-3.12}"
ORANGE_EXCLUDE_NEWER="${ORANGE_EXCLUDE_NEWER:-2026-11-20T00:00:00Z}"
ORANGE_REPO_URL="${ORANGE_REPO_URL:-https://github.com/BennettL569/Orange-agent}"
ORANGE_UV_DOWNLOAD_URL="${ORANGE_UV_DOWNLOAD_URL:-https://github.com/astral-sh/uv/releases/download}"
ORANGE_HOME_DIR="${ORANGE_HOME:-$HOME/.orange}"
RUNTIME_DIR="$ORANGE_HOME_DIR/runtime"

source_arg="${ORANGE_SOURCE:-}"
force=0
dry_run=0
lang="${ORANGE_INSTALL_LANG:-}"

usage() {
  sed -n '2,30p' "$0" 2>/dev/null | sed 's/^# \{0,1\}//' || true
}

while [ $# -gt 0 ]; do
  case "$1" in
    --source) [ $# -ge 2 ] || { echo "install.sh: --source needs a value" >&2; exit 2; }; source_arg="$2"; shift ;;
    --source=*) source_arg="${1#--source=}" ;;
    --version) [ $# -ge 2 ] || { echo "install.sh: --version needs a value" >&2; exit 2; }; ORANGE_VERSION="$2"; shift ;;
    --version=*) ORANGE_VERSION="${1#--version=}" ;;
    --python) [ $# -ge 2 ] || { echo "install.sh: --python needs a value" >&2; exit 2; }; ORANGE_PYTHON="$2"; shift ;;
    --python=*) ORANGE_PYTHON="${1#--python=}" ;;
    --lang) [ $# -ge 2 ] || { echo "install.sh: --lang needs a value" >&2; exit 2; }; lang="$2"; shift ;;
    --lang=*) lang="${1#--lang=}" ;;
    --force) force=1 ;;
    --dry-run) dry_run=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "install.sh: unknown option $1 (see --help)" >&2; exit 2 ;;
  esac
  shift
done
ORANGE_VERSION="${ORANGE_VERSION#v}"

if [ -z "$lang" ]; then
  case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in
    zh*) lang=zh ;;
    *) lang=en ;;
  esac
fi
case "$lang" in zh|zh-CN|zh_CN) lang=zh ;; *) lang=en ;; esac

# msg EN ZH : print the message in the chosen language.
msg() {
  if [ "$lang" = zh ]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi
}
info() { msg "==> $1" "==> $2"; }
die() {
  msg "install.sh: error: $1" "install.sh：错误：$2" >&2
  exit 1
}
run() {
  printf '+'
  printf ' %s' "$@"
  printf '\n'
  if [ "$dry_run" = 0 ]; then "$@"; fi
}

# ---------------------------------------------------------------------------------------------- tools
have() { command -v "$1" >/dev/null 2>&1; }

download() { # download URL FILE
  if have curl; then
    curl --proto '=https,http' --tlsv1.2 -fsSL --retry 3 -o "$2" "$1"
  elif have wget; then
    wget -q -O "$2" "$1"
  else
    die "curl or wget is required" "需要 curl 或 wget"
  fi
}

sha256_of() { # sha256_of FILE -> hex digest on stdout
  if have sha256sum; then
    sha256sum "$1" | awk '{print $1}'
  elif have shasum; then
    shasum -a 256 "$1" | awk '{print $1}'
  else
    die "sha256sum or shasum is required to verify downloads" "需要 sha256sum 或 shasum 来校验下载文件"
  fi
}

version_ge() { # version_ge A B : true if A >= B (numeric x.y.z)
  a="$1"
  b="$2"
  for _ in 1 2 3; do
    ai="${a%%.*}"
    bi="${b%%.*}"
    case "$ai" in '' | *[!0-9]*) ai=0 ;; esac
    case "$bi" in '' | *[!0-9]*) bi=0 ;; esac
    if [ "$ai" -gt "$bi" ]; then return 0; fi
    if [ "$ai" -lt "$bi" ]; then return 1; fi
    case "$a" in *.*) a="${a#*.}" ;; *) a=0 ;; esac
    case "$b" in *.*) b="${b#*.}" ;; *) b=0 ;; esac
  done
  return 0
}

uv_target() {
  os="$(uname -s)"
  arch="$(uname -m)"
  case "$arch" in
    arm64 | aarch64) arch=aarch64 ;;
    x86_64 | amd64) arch=x86_64 ;;
    *) die "unsupported CPU architecture: $arch" "不支持的 CPU 架构：$arch" ;;
  esac
  case "$os" in
    Darwin) echo "$arch-apple-darwin" ;;
    Linux)
      if ldd --version 2>&1 | grep -qi musl; then
        echo "$arch-unknown-linux-musl"
      else
        echo "$arch-unknown-linux-gnu"
      fi
      ;;
    *) die "unsupported system: $os (on Windows use WSL2)" "不支持的系统：$os（Windows 请在 WSL2 中安装）" ;;
  esac
}

# --------------------------------------------------------------------------------------------- 1. uv
UV=""
find_uv() {
  if [ -n "${ORANGE_UV:-}" ]; then
    [ -x "$ORANGE_UV" ] || die "ORANGE_UV=$ORANGE_UV is not executable" "ORANGE_UV=$ORANGE_UV 不是可执行文件"
    UV="$ORANGE_UV"
    return
  fi
  for candidate in "$(command -v uv 2>/dev/null || true)" "$RUNTIME_DIR/bin/uv"; do
    if [ -z "$candidate" ] || [ ! -x "$candidate" ]; then continue; fi
    found="$("$candidate" --version 2>/dev/null | awk '{print $2}')"
    if [ -n "$found" ] && version_ge "$found" "$ORANGE_UV_MIN"; then
      UV="$candidate"
      return
    fi
  done
}

install_uv() {
  target="$(uv_target)"
  base="$ORANGE_UV_DOWNLOAD_URL/$ORANGE_UV_VERSION/uv-$target.tar.gz"
  info "Downloading uv $ORANGE_UV_VERSION ($target) into $RUNTIME_DIR/bin" \
    "正在下载 uv $ORANGE_UV_VERSION（$target）到 $RUNTIME_DIR/bin"
  if [ "$dry_run" = 1 ]; then
    printf '+ download %s\n' "$base"
    UV="$RUNTIME_DIR/bin/uv"
    return
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/orange-uv.XXXXXX")"
  download "$base" "$tmp/uv.tar.gz" ||
    die "could not download $base (behind a firewall? set ORANGE_UV_DOWNLOAD_URL to a mirror, or install uv yourself: pip install uv==$ORANGE_UV_VERSION)" \
      "无法下载 $base（网络受限？可把 ORANGE_UV_DOWNLOAD_URL 设为镜像地址，或自行安装 uv：pip install uv==$ORANGE_UV_VERSION -i <PyPI 镜像>）"
  download "$base.sha256" "$tmp/uv.tar.gz.sha256" || die "could not download $base.sha256" "无法下载 $base.sha256"
  expected="$(awk '{print $1}' "$tmp/uv.tar.gz.sha256")"
  actual="$(sha256_of "$tmp/uv.tar.gz")"
  if [ -z "$expected" ] || [ "$expected" != "$actual" ]; then
    die "checksum mismatch for uv-$target.tar.gz" "uv-$target.tar.gz 校验和不匹配"
  fi
  tar -xzf "$tmp/uv.tar.gz" -C "$tmp"
  mkdir -p "$RUNTIME_DIR/bin"
  for exe in uv uvx; do
    if [ -f "$tmp/uv-$target/$exe" ]; then
      cp "$tmp/uv-$target/$exe" "$RUNTIME_DIR/bin/$exe"
      chmod 755 "$RUNTIME_DIR/bin/$exe"
    fi
  done
  rm -rf "$tmp"
  UV="$RUNTIME_DIR/bin/uv"
  "$UV" --version >/dev/null 2>&1 || die "the downloaded uv does not run" "下载的 uv 无法运行"
}

# ------------------------------------------------------------------------------------- 2. the source
kind=""
source_dir=""
case "$source_arg" in
  "") kind=release; source_arg="$ORANGE_REPO_URL/releases/download/v$ORANGE_VERSION" ;;
  git+*) kind=git ;;
  http://* | https://*) kind=release ;;
  *)
    [ -d "$source_arg" ] || die "source not found: $source_arg" "找不到安装源：$source_arg"
    source_dir="$(cd "$source_arg" && pwd)"
    if [ -f "$source_dir/packages/orange-cli/pyproject.toml" ]; then
      kind=checkout
    elif ls "$source_dir"/orange_cli-*-py3-none-any.whl >/dev/null 2>&1; then
      kind=wheels
    else
      die "$source_arg is neither an Orange checkout nor a folder with Orange wheels" \
        "$source_arg 既不是 Orange 源码目录，也不是包含 Orange wheel 的文件夹"
    fi
    ;;
esac

find_uv
if [ -z "$UV" ]; then
  install_uv
else
  info "Using $UV ($("$UV" --version 2>/dev/null || echo uv))" "使用 $UV（$("$UV" --version 2>/dev/null || echo uv)）"
fi

if [ -n "${UV_DEFAULT_INDEX:-${UV_INDEX_URL:-}}" ]; then
  info "PyPI mirror: ${UV_DEFAULT_INDEX:-${UV_INDEX_URL:-}}" "PyPI 镜像：${UV_DEFAULT_INDEX:-${UV_INDEX_URL:-}}"
fi
if [ -n "${UV_PYTHON_INSTALL_MIRROR:-}" ]; then
  info "Python mirror: $UV_PYTHON_INSTALL_MIRROR" "Python 镜像：$UV_PYTHON_INSTALL_MIRROR"
fi

# Already installed? Leave it alone unless --force (this script never upgrades on its own).
if [ "$dry_run" = 0 ] && "$UV" tool list 2>/dev/null | grep -q '^orange-cli '; then
  current="$("$UV" tool list 2>/dev/null | awk '/^orange-cli /{print $2; exit}')"
  if [ "$force" = 0 ]; then
    msg "Orange ($current) is already installed. Nothing changed; run again with --force to reinstall or upgrade." \
      "Orange（$current）已经安装，未做任何改动；如需重装或升级，请加 --force 重新运行。"
    exit 0
  fi
fi

force_args=""
if [ "$force" = 1 ]; then force_args="--force --reinstall"; fi

wheel_dir=""
fetch_release() { # fetch_release BASE_URL -> verified files in a temporary folder, then copy_wheels
  base="${1%/}"
  info "Downloading Orange from $base" "正在从 $base 下载 Orange"
  if [ "$dry_run" = 1 ]; then
    printf '+ download %s/SHA256SUMS and the files it lists, then install them\n' "$base"
    wheel_dir="$RUNTIME_DIR/wheels/$ORANGE_VERSION"
    return
  fi
  dl="$(mktemp -d "${TMPDIR:-/tmp}/orange-release.XXXXXX")"
  download "$base/SHA256SUMS" "$dl/SHA256SUMS" ||
    die "could not download $base/SHA256SUMS (is the release published and public? otherwise use --source with a checkout, a dist folder or a git URL)" \
      "无法下载 $base/SHA256SUMS（该版本是否已发布且公开？否则请用 --source 指定源码目录、dist 文件夹或 git 地址）"
  while read -r digest name; do
    [ -n "$name" ] || continue
    case "$name" in
      */* | .*) die "unexpected file name in SHA256SUMS: $name" "SHA256SUMS 中的文件名异常：$name" ;;
    esac
    download "$base/$name" "$dl/$name" || die "could not download $base/$name" "无法下载 $base/$name"
    [ "$(sha256_of "$dl/$name")" = "$digest" ] || die "checksum mismatch for $name" "$name 校验和不匹配"
  done <"$dl/SHA256SUMS"
  copy_wheels "$dl"
  rm -rf "$dl"
}

copy_wheels() { # copy_wheels DIR -> $RUNTIME_DIR/wheels/<version> (the installed tool refers to these files)
  ver="$(find "$1" -maxdepth 1 -name 'orange_cli-*-py3-none-any.whl' | head -n 1)"
  [ -n "$ver" ] || die "no orange_cli wheel in $1" "$1 中没有 orange_cli 的 wheel"
  ver="${ver##*/orange_cli-}"
  ORANGE_VERSION="${ver%%-*}"
  wheel_dir="$RUNTIME_DIR/wheels/$ORANGE_VERSION"
  if [ "$dry_run" = 1 ]; then
    printf '+ copy %s/{orange_*.whl,constraints.txt} to %s\n' "$1" "$wheel_dir"
    return
  fi
  [ -f "$1/constraints.txt" ] || die "$1/constraints.txt is missing (made by scripts/build_release.sh)" \
    "$1/constraints.txt 不存在（由 scripts/build_release.sh 生成）"
  if [ -f "$1/SHA256SUMS" ]; then
    while read -r digest name; do
      if [ -z "$name" ] || [ ! -f "$1/$name" ]; then continue; fi
      [ "$(sha256_of "$1/$name")" = "$digest" ] || die "checksum mismatch for $1/$name" "$1/$name 校验和不匹配"
    done <"$1/SHA256SUMS"
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/orange-wheels.XXXXXX")"
  cp "$1"/orange_*-"$ORANGE_VERSION"-py3-none-any.whl "$1/constraints.txt" "$tmp"/
  rm -rf "$wheel_dir"
  mkdir -p "$wheel_dir"
  mv "$tmp"/* "$wheel_dir"/
  rm -rf "$tmp"
}

build_from_checkout() { # build_from_checkout DIR -> wheels + constraints in a temporary folder, then copy_wheels
  if [ ! -f "$1/packages/orange-server/src/orange_server/static/index.html" ]; then
    msg "Note: this checkout has no web build, so the web board will show a 'not built' page. Run scripts/build_web.sh in it first (needs pnpm) if you want the web UI." \
      "注意：该源码目录还没有构建 Web 界面，安装后网页看板会显示「尚未构建」。如需 Web 界面，请先在源码目录运行 scripts/build_web.sh（需要 pnpm）。"
  fi
  out="$(mktemp -d "${TMPDIR:-/tmp}/orange-build.XXXXXX")"
  info "Building the Orange wheels from $1" "正在从 $1 构建 Orange wheel"
  (cd "$1" && run "$UV" build --all-packages --wheel --quiet --out-dir "$out")
  (cd "$1" && run "$UV" export --frozen --no-dev --all-packages --no-emit-workspace --no-hashes --no-annotate \
    --no-header --format requirements-txt --quiet --output-file "$out/constraints.txt")
  if [ "$dry_run" = 1 ]; then
    wheel_dir="$RUNTIME_DIR/wheels/<version>"
  else
    copy_wheels "$out"
  fi
  rm -rf "$out"
}

install_wheels() {
  info "Installing Orange $ORANGE_VERSION (Python $ORANGE_PYTHON)" "正在安装 Orange $ORANGE_VERSION（Python $ORANGE_PYTHON）"
  # The five Orange wheels are passed by path, so they are never looked up on a package index.
  # shellcheck disable=SC2086 # force_args is a deliberate word list
  run "$UV" tool install $force_args --python "$ORANGE_PYTHON" -c "$wheel_dir/constraints.txt" \
    --with "$wheel_dir/orange_core-$ORANGE_VERSION-py3-none-any.whl" \
    --with "$wheel_dir/orange_capabilities-$ORANGE_VERSION-py3-none-any.whl" \
    --with "$wheel_dir/orange_runtime-$ORANGE_VERSION-py3-none-any.whl" \
    --with "$wheel_dir/orange_server-$ORANGE_VERSION-py3-none-any.whl" \
    "$wheel_dir/orange_cli-$ORANGE_VERSION-py3-none-any.whl"
}

case "$kind" in
  release) fetch_release "$source_arg"; install_wheels ;;
  wheels) copy_wheels "$source_dir"; install_wheels ;;
  checkout) build_from_checkout "$source_dir"; install_wheels ;;
  git)
    spec="$source_arg"
    case "$spec" in *'#subdirectory='*) ;; *) spec="$spec#subdirectory=packages/orange-cli" ;; esac
    have git || die "git is required for a git source" "git 安装源需要先安装 git"
    msg "Note: a git source has no web build unless that commit contains one; the web board may show a 'not built' page." \
      "注意：git 安装源通常不含 Web 构建产物，网页看板可能显示「尚未构建」。"
    info "Installing Orange from $spec (Python $ORANGE_PYTHON)" "正在从 $spec 安装 Orange（Python $ORANGE_PYTHON）"
    # shellcheck disable=SC2086 # force_args is a deliberate word list
    run "$UV" tool install $force_args --python "$ORANGE_PYTHON" --exclude-newer "$ORANGE_EXCLUDE_NEWER" "$spec"
    ;;
esac

if [ "$dry_run" = 1 ]; then
  msg "Dry run: nothing was downloaded or installed." "演练模式：没有下载或安装任何东西。"
  exit 0
fi

# ------------------------------------------------------------------------------------ 3. next steps
bin_dir="$("$UV" tool dir --bin 2>/dev/null || echo "$HOME/.local/bin")"
on_path=0
case ":$PATH:" in *":$bin_dir:"*) on_path=1 ;; esac

echo
if [ "$lang" = zh ]; then
  cat <<EOF
Orange 已安装：$bin_dir/orange
EOF
  if [ "$on_path" = 0 ]; then
    cat <<EOF

$bin_dir 不在 PATH 中。请把下面这行加入 ~/.zshrc 或 ~/.bashrc（或运行 "$UV tool update-shell"）：
  export PATH="$bin_dir:\$PATH"
EOF
  fi
  cat <<EOF

先用演示模式试一下（不需要 API key，不调用任何模型）：
  mkdir my-research && cd my-research
  export ORANGE_RUNTIME=demo
  orange init
  orange direction set "面向小语种的检索增强生成"
  orange direction scan
  orange direction select 1
  orange explore start --hours 0.1 --max-rounds 1 --follow
  orange point list
  orange web

接入真实模型（先退出演示模式）：
  orange server stop && unset ORANGE_RUNTIME
  orange provider add deepseek --preset deepseek --key-stdin   # 粘贴 API key 后按 Ctrl-D
  orange model set --app explorer deepseek:deepseek-flash
  完整步骤见 docs/user-guide/zh-CN.md

Orange 不会自动更新。升级时请带 --force 和新的 --version / --source 重新运行本脚本。
EOF
else
  cat <<EOF
Orange is installed: $bin_dir/orange
EOF
  if [ "$on_path" = 0 ]; then
    cat <<EOF

$bin_dir is not on your PATH. Add this line to ~/.zshrc or ~/.bashrc (or run "$UV tool update-shell"):
  export PATH="$bin_dir:\$PATH"
EOF
  fi
  cat <<EOF

Try it in demo mode first (no API keys, no model calls):
  mkdir my-research && cd my-research
  export ORANGE_RUNTIME=demo
  orange init
  orange direction set "Retrieval-augmented generation for low-resource languages"
  orange direction scan
  orange direction select 1
  orange explore start --hours 0.1 --max-rounds 1 --follow
  orange point list
  orange web

Use real models (leave demo mode first):
  orange server stop && unset ORANGE_RUNTIME
  orange provider add deepseek --preset deepseek --key-stdin   # paste the API key, then Ctrl-D
  orange model set --app explorer deepseek:deepseek-flash
  Full walk-through: docs/user-guide/en.md

Orange never updates itself. To upgrade, run this installer again with --force and the new --version / --source.
EOF
fi
