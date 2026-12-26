#!/bin/sh
# Orange installer (plan §5.16). Documentation: packaging/README.md.
#
#   sh install.sh [--source SOURCE] [--version X.Y.Z] [--python 3.12] [--force] [--lang en|zh] [--dry-run]
#                 [--mirror cn|none] [--pypi-mirror URL] [--python-mirror URL] [--uv-mirror URL|pypi]
#   curl -LsSf <release folder>/install.sh | sh -s -- [options]
#
# SOURCE (option --source or env ORANGE_SOURCE):
#   https://…/            a release: a URL folder holding SHA256SUMS, requirements.txt and the five wheels
#                         (default: the GitHub release v$ORANGE_VERSION of BennettL569/Orange-agent)
#   /path/to/dist         the same files in a local folder (made by scripts/build_release.sh)
#   /path/to/Orange-agent a source checkout: wheels are built from it with uv (no Node; the web UI is
#                         included only if scripts/build_web.sh was run in the checkout)
#   git+https://…[@ref]   a git repository: cloned with git (a private one needs your git login), then built
#                         like a checkout (no web UI unless the ref contains a web build)
# Without a published release (or while the repository is private) install from a checkout or from release
# files you were given; the installer says how when the default release cannot be downloaded.
#
# Steps: 1. use `uv` from PATH (>= $ORANGE_UV_MIN) or download the pinned uv $ORANGE_UV_VERSION (sha256 pinned
# in this script) into $ORANGE_HOME/runtime/bin (default ~/.orange/runtime/bin); 2. check every release file
# against SHA256SUMS; 3. create Orange's own environment $ORANGE_HOME/runtime/env with Python $ORANGE_PYTHON
# (uv downloads it into runtime/python and checks it) and install the five Orange wheels and every
# third-party package of uv.lock into it, each checked against its sha256 (uv pip sync --require-hashes);
# 4. link `orange` into ~/.local/bin (ORANGE_BIN_DIR or XDG_BIN_HOME if set; later runs keep the folder of the
# first one); 5. print the next steps.
# Everything installed is below $ORANGE_HOME/runtime. A new version is installed next to the old one, which
# is replaced only when the new one runs, so a failed update leaves the installed Orange as it was.
#
# It never updates anything by itself: no background job, no automatic upgrade. `orange self update` looks for
# a new release, backs up, and runs that release's install.sh. Without --force an existing installation is
# left alone.
#
# Mirrors (users in mainland China: --mirror cn). Each option has a variable; uv's own variables work too:
#   --mirror cn            ORANGE_MIRROR=cn   all three below from mainland-China mirrors (checked 2026-11-28):
#                          PyPI https://pypi.tuna.tsinghua.edu.cn/simple, Python builds
#                          https://registry.npmmirror.com/-/binary/python-build-standalone, uv from that PyPI mirror
#   --pypi-mirror URL      ORANGE_PYPI_MIRROR, UV_DEFAULT_INDEX, UV_INDEX_URL   a PyPI "simple" index
#   --python-mirror URL    ORANGE_PYTHON_MIRROR, UV_PYTHON_INSTALL_MIRROR       a python-build-standalone mirror
#   --uv-mirror URL|pypi   ORANGE_UV_DOWNLOAD_URL   a mirror of github.com/astral-sh/uv/releases/download, or
#                          "pypi": the uv wheel from the PyPI index (checksum pinned here as well)
#   --mirror none          no mirrors, and forget the remembered ones
# After a successful installation the mirror settings are written to $ORANGE_HOME/runtime/install.toml; a later
# run without any mirror option or variable uses them again, and `orange self update` repeats them. Mirror URLs
# with a user name or password are used but never written down. A mirror cannot change what is installed:
# every package is checked against the sha256 recorded in uv.lock. Orange's own release files still come from
# --source (GitHub by default). Nothing is sent anywhere except the downloads themselves: no telemetry.
# Other settings: ORANGE_UV (a uv binary to use), ORANGE_HOME, ORANGE_BIN_DIR, ORANGE_VERSION, ORANGE_PYTHON,
# UV_PYTHON_INSTALL_DIR and UV_PYTHON_PREFERENCE (to use another Python), ORANGE_INSTALL_LANG.
set -eu

ORANGE_VERSION="${ORANGE_VERSION:-0.1.0}"
ORANGE_UV_VERSION="${ORANGE_UV_VERSION:-0.13.9}"
ORANGE_UV_MIN="${ORANGE_UV_MIN:-0.8.0}"
ORANGE_PYTHON="${ORANGE_PYTHON:-3.12}"
ORANGE_REPO_URL="${ORANGE_REPO_URL:-https://github.com/BennettL569/Orange-agent}"
ORANGE_HOME_DIR="${ORANGE_HOME:-$HOME/.orange}"
RUNTIME_DIR="$ORANGE_HOME_DIR/runtime"
RECORD="$RUNTIME_DIR/install.toml"
ENV_DIR="$RUNTIME_DIR/env"
NEW_ENV="$RUNTIME_DIR/env.new"
OLD_ENV="$RUNTIME_DIR/env.old"
BIN_DIR="${ORANGE_BIN_DIR:-${XDG_BIN_HOME:-}}" # empty: the folder of the last installation, or ~/.local/bin

# Where uv comes from when it is not on PATH, and the mainland-China preset (--mirror cn). The same URLs are
# in orange_core/mirrors.py (PRESETS["cn"]); a test keeps the two in step.
UV_GITHUB_DOWNLOAD="https://github.com/astral-sh/uv/releases/download"
CN_PYPI_MIRROR="https://pypi.tuna.tsinghua.edu.cn/simple"
CN_PYTHON_MIRROR="https://registry.npmmirror.com/-/binary/python-build-standalone"
CN_UV_MIRROR="pypi"

source_arg="${ORANGE_SOURCE:-}"
force=0
dry_run=0
lang="${ORANGE_INSTALL_LANG:-}"
mirror="${ORANGE_MIRROR:-}"
pypi_mirror="${ORANGE_PYPI_MIRROR:-${UV_DEFAULT_INDEX:-${UV_INDEX_URL:-}}}"
python_mirror="${ORANGE_PYTHON_MIRROR:-${UV_PYTHON_INSTALL_MIRROR:-}}"
uv_mirror="${ORANGE_UV_DOWNLOAD_URL:-}"

usage() { # the comment block at the top of this file
  awk 'NR == 1 { next } /^#/ { sub(/^# ?/, ""); print; next } { exit }' "$0" 2>/dev/null || true
}

need_value() { [ "$2" -ge 2 ] || { echo "install.sh: $1 needs a value" >&2; exit 2; }; }
while [ $# -gt 0 ]; do
  case "$1" in
    --source) need_value "$1" $#; source_arg="$2"; shift ;;
    --source=*) source_arg="${1#--source=}" ;;
    --version) need_value "$1" $#; ORANGE_VERSION="$2"; shift ;;
    --version=*) ORANGE_VERSION="${1#--version=}" ;;
    --python) need_value "$1" $#; ORANGE_PYTHON="$2"; shift ;;
    --python=*) ORANGE_PYTHON="${1#--python=}" ;;
    --lang) need_value "$1" $#; lang="$2"; shift ;;
    --lang=*) lang="${1#--lang=}" ;;
    --mirror) need_value "$1" $#; mirror="$2"; shift ;;
    --mirror=*) mirror="${1#--mirror=}" ;;
    --pypi-mirror) need_value "$1" $#; pypi_mirror="$2"; shift ;;
    --pypi-mirror=*) pypi_mirror="${1#--pypi-mirror=}" ;;
    --python-mirror) need_value "$1" $#; python_mirror="$2"; shift ;;
    --python-mirror=*) python_mirror="${1#--python-mirror=}" ;;
    --uv-mirror) need_value "$1" $#; uv_mirror="$2"; shift ;;
    --uv-mirror=*) uv_mirror="${1#--uv-mirror=}" ;;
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

# Messages: every variable is written ${like_this}. Without the braces, a full-width character right after
# a name ("$x（") is read as part of the name by some shells in a UTF-8 locale (bash as macOS /bin/sh), and
# `set -u` then stops the script (packaging/install_test.sh caught this; a test keeps it fixed).
# msg EN ZH : print the message in the chosen language.
msg() {
  if [ "$lang" = zh ]; then printf '%s\n' "$2"; else printf '%s\n' "$1"; fi
}
info() { msg "==> $1" "==> $2"; }
note() { msg "    $1" "    $2"; }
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

# ------------------------------------------------------------------------------------------- mirrors
# A mirror URL: http(s), a host, and only characters that are safe in a URL, in TOML and in messages.
valid_url() {
  printf '%s' "$1" | LC_ALL=C grep -Eq '^https?://[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~:/?#@!&()*+,;=%-]*)?$' ||
    printf '%s' "$1" | LC_ALL=C grep -Eq '^https?://[A-Za-z0-9._~%!&()*+,;=:-]+@[A-Za-z0-9.-]+(:[0-9]+)?(/[A-Za-z0-9._~:/?#@!&()*+,;=%-]*)?$'
}
has_credentials() { printf '%s' "$1" | LC_ALL=C grep -Eq '^[A-Za-z][A-Za-z0-9+.-]*://[^/]*@'; }
redact() { printf '%s' "$1" | sed 's#^\([A-Za-z][A-Za-z0-9+.-]*://\)[^/]*@#\1***@#'; }

check_url() { # check_url OPTION VALUE : die unless VALUE is empty or a usable mirror URL
  [ -n "$2" ] || return 0
  if ! valid_url "$2"; then
    die "$1: not a usable mirror URL: $(redact "$2") (http:// or https://, no spaces or quotes)" \
      "$1：不是可用的镜像地址：$(redact "$2")（需以 http:// 或 https:// 开头，不能含空格或引号）"
  fi
  case "$2" in
    http://*) note "Warning: $1 uses plain http; downloads are not encrypted (checksums are still checked)." \
      "警告：$1 用的是不加密的 http（下载的文件仍会校验）。" ;;
  esac
}

record_value() { # record_value KEY -> value of `KEY = "…"` in install.toml (empty if missing)
  [ -f "$RECORD" ] || return 0
  sed -n "s/^$1 = \"\\(.*\\)\"\$/\\1/p" "$RECORD" 2>/dev/null | head -n 1
}

if [ -z "$BIN_DIR" ]; then
  BIN_DIR="$(record_value bin_dir)"
  case "$BIN_DIR" in /*) ;; *) BIN_DIR="$HOME/.local/bin" ;; esac
fi

mirror_given=0
if [ -n "${mirror}${pypi_mirror}${python_mirror}${uv_mirror}" ]; then mirror_given=1; fi
remembered=0
if [ "$mirror_given" = 0 ] && [ -f "$RECORD" ]; then
  mirror="$(record_value mirror)"
  pypi_mirror="$(record_value pypi_mirror)"
  python_mirror="$(record_value python_mirror)"
  uv_mirror="$(record_value uv_mirror)"
  case "$mirror" in cn | "") ;; *) mirror="" ;; esac
  for value in "$pypi_mirror" "$python_mirror"; do
    if [ -n "$value" ] && ! valid_url "$value"; then pypi_mirror=""; python_mirror=""; uv_mirror=""; mirror=""; fi
  done
  case "$uv_mirror" in "" | pypi) ;; *) valid_url "$uv_mirror" || uv_mirror="" ;; esac
  if [ -n "${mirror}${pypi_mirror}${python_mirror}${uv_mirror}" ]; then remembered=1; fi
fi

case "$mirror" in
  "") ;;
  cn)
    [ -n "$pypi_mirror" ] || pypi_mirror="$CN_PYPI_MIRROR"
    [ -n "$python_mirror" ] || python_mirror="$CN_PYTHON_MIRROR"
    [ -n "$uv_mirror" ] || uv_mirror="$CN_UV_MIRROR"
    ;;
  none) ;;
  *) die "--mirror must be cn or none, not ${mirror}" "--mirror 只能是 cn 或 none，而不是 ${mirror}" ;;
esac
check_url --pypi-mirror "$pypi_mirror"
check_url --python-mirror "$python_mirror"
case "$uv_mirror" in "" | pypi) ;; *) check_url --uv-mirror "$uv_mirror" ;; esac

# uv reads these itself (also for the Python download); --default-index and --index-url must not both be set.
if [ -n "$pypi_mirror" ]; then
  UV_DEFAULT_INDEX="$pypi_mirror"
  export UV_DEFAULT_INDEX
  unset UV_INDEX_URL 2>/dev/null || true
fi
if [ -n "$python_mirror" ]; then
  UV_PYTHON_INSTALL_MIRROR="$python_mirror"
  export UV_PYTHON_INSTALL_MIRROR
fi
# Orange's Python lives in runtime/python and is one uv manages (it downloads and checks it), so the
# environment does not break when a system or Homebrew Python is upgraded. Either variable set by the user wins.
if [ -z "${UV_PYTHON_INSTALL_DIR:-}" ]; then
  UV_PYTHON_INSTALL_DIR="$RUNTIME_DIR/python"
  export UV_PYTHON_INSTALL_DIR
fi
if [ -z "${UV_PYTHON_PREFERENCE:-}" ]; then
  UV_PYTHON_PREFERENCE=only-managed
  export UV_PYTHON_PREFERENCE
fi

# ------------------------------------------------------------------------------------------ uv target
uv_target() {
  os="$(uname -s)"
  arch="$(uname -m)"
  case "$arch" in
    arm64 | aarch64) arch=aarch64 ;;
    x86_64 | amd64) arch=x86_64 ;;
    *) die "unsupported CPU architecture: ${arch}" "不支持的 CPU 架构：${arch}" ;;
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
    *) die "unsupported system: ${os} (on Windows use WSL2)" "不支持的系统：${os}（Windows 请在 WSL2 中安装）" ;;
  esac
}

# Checksums of the pinned uv, from the GitHub release assets and PyPI (checked 2026-11-28). A download from
# any mirror must match them; another ORANGE_UV_VERSION falls back to the release's published .sha256.
ORANGE_UV_PINNED="0.13.9"
pinned_uv_tarball_sha256() { # TARGET
  [ "$ORANGE_UV_VERSION" = "$ORANGE_UV_PINNED" ] || return 0
  case "$1" in
    aarch64-apple-darwin) echo 5aeca67f2283f75235de40d0bd9c0a5bbc5fce23b6d48b3bf9fa1b2db08382ca ;;
    x86_64-apple-darwin) echo 617a3211261b0fc739562f0071aa34e9739797c510208ede8e2977c30903d041 ;;
    aarch64-unknown-linux-gnu) echo 0797542018e541a9288855df555c8077eed06f7a47d206362030480e8ecc9f3d ;;
    x86_64-unknown-linux-gnu) echo a7fbaff2b9a271d85c1bdb540941090fd1ce011797b4abeb48e4dcd39c2471d5 ;;
    aarch64-unknown-linux-musl) echo 37fbb7c5bc66cf99c12aa881949d216181e201dec449772c4329e56487d61179 ;;
    x86_64-unknown-linux-musl) echo 58ccf5f1792b8a5a88d01bc910ea131a8b3db4a319a17ad5fad75e0845a3e271 ;;
  esac
}
pinned_uv_wheel() { # TARGET -> "FILE SHA256" of the uv wheel on PyPI (pinned version only)
  [ "$ORANGE_UV_VERSION" = "$ORANGE_UV_PINNED" ] || return 0
  case "$1" in
    aarch64-apple-darwin)
      echo "uv-0.13.9-py3-none-macosx_11_0_arm64.whl 66c512266d633bef48384a1f53003f41f2a8e7b36fe6e7fbfd3e0fd52d96fa63" ;;
    x86_64-apple-darwin)
      echo "uv-0.13.9-py3-none-macosx_10_12_x86_64.whl c16ed11e013557536b3e60065f1b912f6407bd6518e041b961e23ef9e6b4fbf5" ;;
    x86_64-unknown-linux-gnu)
      echo "uv-0.13.9-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl d7f459fe4fd247d830351c75686d3996ace3c6f3f728eb0e85a30b7ada0cef19" ;;
    aarch64-unknown-linux-gnu | aarch64-unknown-linux-musl)
      echo "uv-0.13.9-py3-none-manylinux_2_17_aarch64.manylinux2014_aarch64.musllinux_1_1_aarch64.whl 5435c5ce14a56431208ca0996416d310f1598e8c2c8ba707688985a16bb82dbe" ;;
    x86_64-unknown-linux-musl)
      echo "uv-0.13.9-py3-none-musllinux_1_1_x86_64.whl 2c45530751517d6c3bbc69a19473f6effe47cce047bede01ffd8af7ea7b36b25" ;;
  esac
}

# --------------------------------------------------------------------------------------------- 1. uv
UV=""
uv_origin="path"
find_uv() {
  if [ -n "${ORANGE_UV:-}" ]; then
    [ -x "$ORANGE_UV" ] || die "ORANGE_UV=${ORANGE_UV} is not executable" "ORANGE_UV=${ORANGE_UV} 不是可执行文件"
    UV="$ORANGE_UV"
    return
  fi
  for candidate in "$(command -v uv 2>/dev/null || true)" "$RUNTIME_DIR/bin/uv"; do
    if [ -z "$candidate" ] || [ ! -x "$candidate" ]; then continue; fi
    found="$("$candidate" --color never --version 2>/dev/null | awk '{print $2}')"
    if [ -n "$found" ] && version_ge "$found" "$ORANGE_UV_MIN"; then
      UV="$candidate"
      return
    fi
  done
}

place_uv() { # place_uv DIR_WITH_UV_AND_UVX -> $RUNTIME_DIR/bin
  mkdir -p "$RUNTIME_DIR/bin"
  for exe in uv uvx; do
    if [ -f "$1/$exe" ]; then
      cp "$1/$exe" "$RUNTIME_DIR/bin/$exe"
      chmod 755 "$RUNTIME_DIR/bin/$exe"
    fi
  done
  UV="$RUNTIME_DIR/bin/uv"
  uv_origin="downloaded"
  "$UV" --version >/dev/null 2>&1 || die "the downloaded uv does not run" "下载的 uv 无法运行"
}

install_uv_release() { # from GitHub or a mirror of its release downloads
  target="$1"
  base_url="${uv_mirror:-$UV_GITHUB_DOWNLOAD}"
  base_url="${base_url%/}"
  url="$base_url/$ORANGE_UV_VERSION/uv-$target.tar.gz"
  info "Downloading uv ${ORANGE_UV_VERSION} (${target}) from $(redact "$base_url") into ${RUNTIME_DIR}/bin" \
    "正在从 $(redact "$base_url") 下载 uv ${ORANGE_UV_VERSION}（${target}）到 ${RUNTIME_DIR}/bin"
  if [ "$dry_run" = 1 ]; then
    printf '+ download %s\n' "$(redact "$url")"
    UV="$RUNTIME_DIR/bin/uv"
    return
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/orange-uv.XXXXXX")"
  download "$url" "$tmp/uv.tar.gz" ||
    die "could not download $(redact "$url") (behind a firewall? try --mirror cn, or install uv yourself: pip install uv==${ORANGE_UV_VERSION})" \
      "无法下载 $(redact "$url")（网络受限？可加 --mirror cn 重新运行，或自行安装 uv：pip install uv==${ORANGE_UV_VERSION} -i <PyPI 镜像>）"
  expected="$(pinned_uv_tarball_sha256 "$target")"
  if [ -z "$expected" ]; then
    note "uv ${ORANGE_UV_VERSION} is not the pinned ${ORANGE_UV_PINNED}: checked against the published .sha256 only." \
      "uv ${ORANGE_UV_VERSION} 不是固定的 ${ORANGE_UV_PINNED}：只能用发布页上的 .sha256 校验。"
    download "$url.sha256" "$tmp/uv.tar.gz.sha256" || die "could not download $(redact "$url").sha256" "无法下载 $(redact "$url").sha256"
    expected="$(awk '{print $1}' "$tmp/uv.tar.gz.sha256")"
  fi
  actual="$(sha256_of "$tmp/uv.tar.gz")"
  if [ -z "$expected" ] || [ "$expected" != "$actual" ]; then
    rm -rf "$tmp"
    die "checksum mismatch for uv-${target}.tar.gz" "uv-${target}.tar.gz 校验和不匹配"
  fi
  tar -xzf "$tmp/uv.tar.gz" -C "$tmp"
  place_uv "$tmp/uv-$target"
  rm -rf "$tmp"
}

resolve_url() { # resolve_url BASE_URL_ENDING_IN_SLASH HREF -> absolute URL
  base="$1"
  href="$2"
  case "$href" in
    http://* | https://*) printf '%s\n' "$href"; return ;;
    /*) printf '%s%s\n' "$(printf '%s' "$base" | sed 's#^\(https*://[^/]*\).*#\1#')" "$href"; return ;;
  esac
  while :; do
    case "$href" in
      ../*) href="${href#../}"; base="${base%/}"; base="${base%/*}/" ;;
      ./*) href="${href#./}" ;;
      *) break ;;
    esac
  done
  printf '%s%s\n' "$base" "$href"
}

extract_wheel_scripts() { # extract_wheel_scripts WHEEL DIR : the *.data/scripts/ files of a wheel
  if have unzip; then
    unzip -q -o "$1" '*.data/scripts/*' -d "$2"
  elif have python3; then
    python3 -I -c 'import sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as z:
    for n in z.namelist():
        if ".data/scripts/" in n:
            z.extract(n, sys.argv[2])' "$1" "$2"
  else
    die "unzip or python3 is needed to unpack the uv wheel (or use --uv-mirror with a GitHub-release mirror)" \
      "需要 unzip 或 python3 来解压 uv 的 wheel（也可以用 --uv-mirror 指定 GitHub 发布页的镜像）"
  fi
}

install_uv_pypi() { # the uv wheel from the PyPI index (--uv-mirror pypi, part of --mirror cn)
  target="$1"
  index="${pypi_mirror:-https://pypi.org/simple}"
  wheel="$(pinned_uv_wheel "$target")"
  [ -n "$wheel" ] ||
    die "uv from a PyPI index needs the pinned uv ${ORANGE_UV_PINNED} (ORANGE_UV_VERSION=${ORANGE_UV_VERSION}); use --uv-mirror URL instead" \
      "从 PyPI 镜像安装 uv 只支持固定版本 ${ORANGE_UV_PINNED}（当前 ORANGE_UV_VERSION=${ORANGE_UV_VERSION}）；请改用 --uv-mirror 指定地址"
  file="${wheel%% *}"
  expected="${wheel#* }"
  page="${index%/}/uv/"
  info "Downloading uv ${ORANGE_UV_VERSION} (${file}) from $(redact "$index") into ${RUNTIME_DIR}/bin" \
    "正在从 $(redact "$index") 下载 uv ${ORANGE_UV_VERSION}（${file}）到 ${RUNTIME_DIR}/bin"
  if [ "$dry_run" = 1 ]; then
    printf '+ download %s, find %s, check sha256 %s\n' "$(redact "$page")" "$file" "$expected"
    UV="$RUNTIME_DIR/bin/uv"
    return
  fi
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/orange-uv.XXXXXX")"
  download "$page" "$tmp/index.html" ||
    die "could not read $(redact "$page") (is the PyPI mirror reachable?)" "无法读取 $(redact "$page")（PyPI 镜像能否访问？）"
  href="$(tr '<' '\n' <"$tmp/index.html" | grep -F "$file" | sed -n 's/.*href="\([^"#]*\).*/\1/p' | head -n 1)"
  [ -n "$href" ] || { rm -rf "$tmp"; die "$(redact "$page") does not list ${file}" "$(redact "$page") 中没有 ${file}"; }
  url="$(resolve_url "$page" "$href")"
  download "$url" "$tmp/$file" || { rm -rf "$tmp"; die "could not download $(redact "$url")" "无法下载 $(redact "$url")"; }
  if [ "$(sha256_of "$tmp/$file")" != "$expected" ]; then
    rm -rf "$tmp"
    die "checksum mismatch for ${file} from $(redact "$index")" "从 $(redact "$index") 下载的 ${file} 校验和不匹配"
  fi
  extract_wheel_scripts "$tmp/$file" "$tmp/x"
  place_uv "$(find "$tmp/x" -type d -path '*.data/scripts' | head -n 1)"
  rm -rf "$tmp"
}

install_uv() {
  target="$(uv_target)"
  if [ "$uv_mirror" = pypi ]; then install_uv_pypi "$target"; else install_uv_release "$target"; fi
}

# ------------------------------------------------------------------------------------- 2. the source
kind=""
source_dir=""
default_source=0
case "$source_arg" in
  "") kind=release; default_source=1; source_arg="$ORANGE_REPO_URL/releases/download/v$ORANGE_VERSION" ;;
  git+*) kind=git ;;
  http://* | https://*) kind=release ;;
  *)
    [ -d "$source_arg" ] || die "source not found: ${source_arg}" "找不到安装源：${source_arg}"
    source_dir="$(cd "$source_arg" && pwd)"
    if [ -f "$source_dir/packages/orange-cli/pyproject.toml" ]; then
      kind=checkout
    elif ls "$source_dir"/orange_cli-*-py3-none-any.whl >/dev/null 2>&1; then
      kind=wheels
    else
      die "${source_arg} is neither an Orange checkout nor a folder with Orange wheels" \
        "${source_arg} 既不是 Orange 源码目录，也不是包含 Orange wheel 的文件夹"
    fi
    ;;
esac

# Orange home is private (plan §5.17: it holds server.json with the access token). A plain `mkdir -p` of
# runtime/bin would create it with the umask's 0755, and `orange doctor` would then warn about it.
if [ "$dry_run" = 0 ]; then
  if [ ! -d "$ORANGE_HOME_DIR" ]; then
    (umask 077 && mkdir -p "$ORANGE_HOME_DIR")
  elif [ -n "$(find "$ORANGE_HOME_DIR" -maxdepth 0 \( -perm -040 -o -perm -004 -o -perm -001 -o -perm -010 \) 2>/dev/null)" ]; then
    chmod go-rwx "$ORANGE_HOME_DIR" &&
      note "Made ${ORANGE_HOME_DIR} private (chmod 700), as Orange expects." \
        "已把 ${ORANGE_HOME_DIR} 设为仅自己可访问（chmod 700），这是 Orange 的要求。"
  fi
fi

if [ "$remembered" = 1 ]; then
  info "Using the mirror settings of the last installation (${RECORD}); --mirror none drops them" \
    "沿用上次安装记下的镜像设置（${RECORD}）；加 --mirror none 可不再使用"
fi
if [ -n "$pypi_mirror" ]; then info "PyPI mirror: $(redact "$pypi_mirror")" "PyPI 镜像：$(redact "$pypi_mirror")"; fi
if [ -n "$python_mirror" ]; then info "Python mirror: $(redact "$python_mirror")" "Python 镜像：$(redact "$python_mirror")"; fi

find_uv
if [ -z "$UV" ]; then
  install_uv
else
  uv_text="$("$UV" --color never --version 2>/dev/null || echo uv)"
  info "Using ${UV} (${uv_text})" "使用 ${UV}（${uv_text}）"
fi

# Already installed? Leave it alone unless --force (this script never upgrades on its own). Installers before
# 2026-12 made a uv tool `orange-cli` instead of runtime/env; --force replaces it with runtime/env.
previous=""
old_tool=0
if [ -x "$ENV_DIR/bin/orange" ]; then
  previous="$(record_value orange_version)"
  previous="${previous:-?}"
elif [ -x "$UV" ] && "$UV" --color never tool list 2>/dev/null | grep -q '^orange-cli '; then
  old_tool=1
  previous="$("$UV" --color never tool list 2>/dev/null | awk '/^orange-cli /{print $2; exit}')"
  previous="${previous#v}"
fi
if [ -n "$previous" ] && [ "$force" = 0 ]; then
  msg "Orange (${previous}) is already installed. Nothing changed; run again with --force to reinstall or upgrade (orange self update does this for you)." \
    "Orange（${previous}）已经安装，未做任何改动；如需重装或升级，请加 --force 重新运行（orange self update 会替你完成）。"
  exit 0
fi

# ------------------------------------------------------------------ 3. release files -> wheel folder
wheel_dir=""
release_missing() { # the default GitHub release is not there (not published yet, or a private repository)
  checkout=""
  case "$0" in
    */*)
      here="$(cd "$(dirname "$0")" 2>/dev/null && pwd || true)"
      if [ -n "$here" ] && [ -f "$here/../packages/orange-cli/pyproject.toml" ]; then checkout="$(cd "$here/.." && pwd)"; fi
      ;;
  esac
  {
    msg "install.sh: error: Orange ${ORANGE_VERSION} could not be downloaded from ${ORANGE_REPO_URL}/releases:" \
      "install.sh：错误：无法从 ${ORANGE_REPO_URL}/releases 下载 Orange ${ORANGE_VERSION}："
    msg "    no release v${ORANGE_VERSION} has been published there yet, the repository is private, or GitHub could not be reached." \
      "    那里还没有发布 v${ORANGE_VERSION}、代码仓库是私有的，或者无法连接 GitHub。"
    if [ -n "$checkout" ]; then
      msg "    This installer is part of the source checkout ${checkout}; install from it:" \
        "    本安装脚本位于源码目录 ${checkout} 中，可以直接从它安装："
      printf '      sh "%s/packaging/install.sh" --source "%s"\n' "$checkout" "$checkout"
    else
      msg "    Install from a source checkout instead (a private repository needs your GitHub login, e.g. gh repo clone):" \
        "    请改为从源码目录安装（私有仓库需要你的 GitHub 登录，例如 gh repo clone）："
      printf '      git clone %s.git orange-src\n' "$ORANGE_REPO_URL"
      printf '      sh orange-src/packaging/install.sh --source orange-src\n'
    fi
    msg "    or from release files you were given (a folder or URL with SHA256SUMS): sh install.sh --source <folder>" \
      "    或者从别人给你的版本文件安装（含 SHA256SUMS 的文件夹或网址）：sh install.sh --source <文件夹>"
    msg "    Details: packaging/README.md, \"Installing without a published release\"." \
      "    详见 packaging/README.md 的「Installing without a published release」一节。"
  } >&2
  exit 1
}

fetch_release() { # fetch_release BASE_URL -> verified files in a temporary folder, then copy_wheels
  base="${1%/}"
  info "Downloading Orange from $(redact "$base")" "正在从 $(redact "$base") 下载 Orange"
  if [ "$dry_run" = 1 ]; then
    printf '+ download %s/SHA256SUMS and the files it lists, check them, then install them\n' "$(redact "$base")"
    wheel_dir="$RUNTIME_DIR/wheels/$ORANGE_VERSION"
    return
  fi
  dl="$(mktemp -d "${TMPDIR:-/tmp}/orange-release.XXXXXX")"
  if ! download "$base/SHA256SUMS" "$dl/SHA256SUMS"; then
    rm -rf "$dl"
    if [ "$default_source" = 1 ]; then release_missing; fi
    die "could not download $(redact "$base")/SHA256SUMS (is the release published and reachable? otherwise use --source with a checkout, a dist folder or a git URL)" \
      "无法下载 $(redact "$base")/SHA256SUMS（该版本是否已发布、能否访问？否则请用 --source 指定源码目录、dist 文件夹或 git 地址）"
  fi
  while read -r digest name; do
    [ -n "$name" ] || continue
    name="${name#\*}"
    case "$name" in
      */* | .*) die "unexpected file name in SHA256SUMS: ${name}" "SHA256SUMS 中的文件名异常：${name}" ;;
    esac
    download "$base/$name" "$dl/$name" || die "could not download $(redact "$base")/${name}" "无法下载 $(redact "$base")/${name}"
    [ "$(sha256_of "$dl/$name")" = "$digest" ] || die "checksum mismatch for ${name}" "${name} 校验和不匹配"
  done <"$dl/SHA256SUMS"
  copy_wheels "$dl"
  rm -rf "$dl"
}

copy_wheels() { # copy_wheels DIR -> $RUNTIME_DIR/wheels/<version>: the five wheels, requirements.txt
  ver="$(find "$1" -maxdepth 1 -name 'orange_cli-*-py3-none-any.whl' | head -n 1)"
  [ -n "$ver" ] || die "no orange_cli wheel in ${1}" "${1} 中没有 orange_cli 的 wheel"
  ver="${ver##*/orange_cli-}"
  ORANGE_VERSION="${ver%%-*}"
  wheel_dir="$RUNTIME_DIR/wheels/$ORANGE_VERSION"
  if [ "$dry_run" = 1 ]; then
    printf '+ copy %s/{orange_*.whl,requirements.txt} to %s\n' "$1" "$wheel_dir"
    return
  fi
  [ -f "$1/requirements.txt" ] || die "${1}/requirements.txt is missing (made by scripts/build_release.sh; release files of Orange before 2026-12 had constraints.txt instead: use this release's own install.sh)" \
    "${1}/requirements.txt 不存在（由 scripts/build_release.sh 生成；2026-12 之前的版本文件只有 constraints.txt：请用该版本自带的 install.sh）"
  if [ -f "$1/SHA256SUMS" ]; then
    while read -r digest name; do
      name="${name#\*}"
      if [ -z "$name" ] || [ ! -f "$1/$name" ]; then continue; fi
      [ "$(sha256_of "$1/$name")" = "$digest" ] || die "checksum mismatch for ${1}/${name}" "${1}/${name} 校验和不匹配"
    done <"$1/SHA256SUMS"
  fi
  for pkg in core capabilities runtime server cli; do
    [ -f "$1/orange_${pkg}-${ORANGE_VERSION}-py3-none-any.whl" ] ||
      die "orange_${pkg}-${ORANGE_VERSION}-py3-none-any.whl is missing in ${1}" "${1} 中缺少 orange_${pkg}-${ORANGE_VERSION}-py3-none-any.whl"
  done
  tmp="$(mktemp -d "${TMPDIR:-/tmp}/orange-wheels.XXXXXX")"
  cp "$1"/orange_*-"$ORANGE_VERSION"-py3-none-any.whl "$1/requirements.txt" "$tmp"/
  rm -rf "$wheel_dir"
  mkdir -p "$wheel_dir"
  mv "$tmp"/* "$wheel_dir"/
  rm -rf "$tmp"
}

newer_web_source() { # newer_web_source DIR -> one web source or message catalog changed after the last web build
  build="$1/packages/orange-server/src/orange_server/static/index.html"
  for dir in "$1/web/app/src" "$1/web/sdk/src" "$1/content/locales"; do
    [ -d "$dir" ] || continue
    find "$dir" -name __tests__ -prune -o -type f -newer "$build" -print
  done | head -n 1
}

build_from_checkout() { # build_from_checkout DIR -> wheels + requirements in a temporary folder, then copy_wheels
  if [ ! -f "$1/packages/orange-server/src/orange_server/static/index.html" ]; then
    msg "Note: this checkout has no web build, so the web board will show a 'not built' page. Run scripts/build_web.sh in it first (needs pnpm) if you want the web UI." \
      "注意：该源码目录还没有构建 Web 界面，安装后网页看板会显示「尚未构建」。如需 Web 界面，请先在源码目录运行 scripts/build_web.sh（需要 pnpm）。"
  elif [ -n "$(newer_web_source "$1")" ]; then
    msg "Note: the web build in this checkout is older than its web sources, so the installed web UI would lack recent changes. Run scripts/build_web.sh in it first (needs pnpm)." \
      "注意：该源码目录里的 Web 界面构建得比源码早，安装后的网页会缺少最近的改动。请先在源码目录运行 scripts/build_web.sh（需要 pnpm）。"
  fi
  info "Building the Orange wheels from ${1}" "正在从 ${1} 构建 Orange wheel"
  if [ "$dry_run" = 1 ]; then
    printf '+ cd %s\n' "$1"
    run "$UV" build --all-packages --wheel --quiet --out-dir "<build>"
    run "$UV" export --frozen --no-dev --all-packages --no-emit-workspace --no-annotate \
      --no-header --format requirements-txt --quiet --output-file "<build>/requirements.txt"
    wheel_dir="$RUNTIME_DIR/wheels/<version>"
    return
  fi
  out="$(mktemp -d "${TMPDIR:-/tmp}/orange-build.XXXXXX")"
  (cd "$1" && run "$UV" build --all-packages --wheel --quiet --out-dir "$out") ||
    die "could not build the wheels in ${1}" "无法在 ${1} 中构建 wheel"
  # every third-party package of uv.lock with its sha256 (the release's requirements.txt)
  (cd "$1" && run "$UV" export --frozen --no-dev --all-packages --no-emit-workspace --no-annotate \
    --no-header --format requirements-txt --quiet --output-file "$out/requirements.txt") ||
    die "could not export the pinned packages of ${1}/uv.lock" "无法导出 ${1}/uv.lock 中固定的依赖"
  copy_wheels "$out"
  rm -rf "$out"
}

clone_git() { # clone_git git+URL[@REF] -> build_from_checkout of a clone
  have git || die "git is required for a git source" "git 安装源需要先安装 git"
  spec="${1#git+}"
  spec="${spec%%#*}"
  scheme="${spec%%://*}"
  rest="${spec#*://}"
  host="${rest%%/*}"
  path="${rest#*/}"
  ref=""
  case "$path" in *@*) ref="${path##*@}"; path="${path%@*}" ;; esac
  url="$scheme://$host/$path"
  src="$(mktemp -d "${TMPDIR:-/tmp}/orange-git.XXXXXX")"
  info "Cloning $(redact "$url")${ref:+ at ${ref}}" "正在克隆 $(redact "$url")${ref:+（${ref}）}"
  if [ -z "$ref" ]; then
    run git clone --quiet --depth 1 "$url" "$src/orange" || die "git clone $(redact "$url") failed" "git clone $(redact "$url") 失败"
  elif ! run git clone --quiet --depth 1 --branch "$ref" "$url" "$src/orange" 2>/dev/null; then
    rm -rf "$src/orange"
    # a commit id is not a branch or tag: full clone, then check it out
    run git clone --quiet "$url" "$src/orange" || die "git clone $(redact "$url") failed" "git clone $(redact "$url") 失败"
    run git -C "$src/orange" checkout --quiet "$ref" || die "${ref} not found in $(redact "$url")" "$(redact "$url") 中找不到 ${ref}"
  fi
  if [ "$dry_run" = 0 ] && [ ! -f "$src/orange/packages/orange-cli/pyproject.toml" ]; then
    die "$(redact "$url") is not an Orange repository" "$(redact "$url") 不是 Orange 的代码仓库"
  fi
  build_from_checkout "$src/orange"
  rm -rf "$src"
}

case "$kind" in
  release) fetch_release "$source_arg" ;;
  wheels) copy_wheels "$source_dir" ;;
  checkout) build_from_checkout "$source_dir" ;;
  git) clone_git "$source_arg" ;;
esac

# ------------------------------------------------------------- 4. Orange's environment, hash-checked
# install-requirements.txt: requirements.txt (third-party, sha256 from uv.lock) plus the five Orange wheels by
# path with their sha256. By path, so the Orange names are never looked up on a package index (§2.4 of the
# README), and with --require-hashes, so neither a mirror nor the cache can substitute a file.
write_requirements() {
  {
    cat "$wheel_dir/requirements.txt"
    echo "# the Orange wheels of this folder (packaging/install.sh)"
    for pkg in core capabilities runtime server cli; do
      file="orange_${pkg}-${ORANGE_VERSION}-py3-none-any.whl"
      printf './%s --hash=sha256:%s\n' "$file" "$(sha256_of "$wheel_dir/$file")"
    done
  } >"$wheel_dir/install-requirements.txt"
}

info "Installing Orange ${ORANGE_VERSION} into ${ENV_DIR} (Python ${ORANGE_PYTHON})" \
  "正在把 Orange ${ORANGE_VERSION} 安装到 ${ENV_DIR}（Python ${ORANGE_PYTHON}）"
if [ "$dry_run" = 0 ]; then
  write_requirements
  rm -rf "$NEW_ENV"
fi
run "$UV" venv --no-project --relocatable --quiet --python "$ORANGE_PYTHON" "$NEW_ENV" ||
  die "could not create the environment ${NEW_ENV} with Python ${ORANGE_PYTHON}" "无法用 Python ${ORANGE_PYTHON} 创建环境 ${NEW_ENV}"
# relative wheel paths in install-requirements.txt are read from the current folder
if [ "$dry_run" = 1 ]; then
  printf '+ cd %s\n' "$wheel_dir"
  run "$UV" pip sync --python "$NEW_ENV/bin/python" --require-hashes install-requirements.txt
elif ! (cd "$wheel_dir" && run "$UV" pip sync --python "$NEW_ENV/bin/python" --require-hashes install-requirements.txt); then
  rm -rf "$NEW_ENV"
  die "installing the packages failed; the installed Orange (if any) is unchanged" "安装依赖失败；已安装的 Orange（如果有）没有改动"
fi
if [ "$dry_run" = 0 ]; then
  if ! "$NEW_ENV/bin/orange" --version >/dev/null 2>&1; then
    rm -rf "$NEW_ENV"
    die "the new environment does not run orange; the installed Orange (if any) is unchanged" \
      "新环境无法运行 orange；已安装的 Orange（如果有）没有改动"
  fi
  # switch: only now is the old environment replaced (it is relocatable, so it may be renamed)
  rm -rf "$OLD_ENV"
  if [ -d "$ENV_DIR" ]; then mv "$ENV_DIR" "$OLD_ENV"; fi
  if ! mv "$NEW_ENV" "$ENV_DIR"; then
    if [ -d "$OLD_ENV" ]; then mv "$OLD_ENV" "$ENV_DIR"; fi
    die "could not move ${NEW_ENV} to ${ENV_DIR}" "无法把 ${NEW_ENV} 移动到 ${ENV_DIR}"
  fi
  # From here on the new version is installed: nothing below may stop the script (a non-zero exit would
  # tell `orange self update` that nothing changed), so every later step only notes what it could not do.
  rm -rf "$OLD_ENV" 2>/dev/null ||
    note "Could not remove the previous environment ${OLD_ENV}; you can delete it." \
      "无法删除上一个环境 ${OLD_ENV}；可以自行删除它。"
  # the wheels of earlier versions are no longer needed
  for old in "$RUNTIME_DIR"/wheels/*; do
    if [ -d "$old" ] && [ "$old" != "$wheel_dir" ]; then rm -rf "$old" 2>/dev/null || true; fi
  done
else
  printf '+ %s --version, then rename %s to %s\n' "$NEW_ENV/bin/orange" "$NEW_ENV" "$ENV_DIR"
fi

# ---------------------------------------------------------------- 5. the old uv tool, the orange link
if [ "$old_tool" = 1 ]; then
  info "Removing the old installation (uv tool orange-cli); Orange now lives in ${ENV_DIR}" \
    "正在移除旧的安装（uv tool orange-cli）；Orange 现在位于 ${ENV_DIR}"
  run "$UV" --color never tool uninstall orange-cli ||
    note "Could not remove it; run \"uv tool uninstall orange-cli\" yourself." "无法移除；请自行运行 \"uv tool uninstall orange-cli\"。"
fi

link="$BIN_DIR/orange"
target="$ENV_DIR/bin/orange"
linked=1
if [ -L "$link" ]; then
  current="$(readlink "$link" 2>/dev/null || true)"
  case "$current" in
    "$target" | "$RUNTIME_DIR"/* | */orange-cli/*) ;;
    *) if [ -e "$link" ]; then linked=0; fi ;;
  esac
elif [ -e "$link" ]; then
  linked=0
fi
if [ "$linked" = 1 ]; then
  # not fatal: the environment is already switched (see above)
  if { [ "$dry_run" = 1 ] || mkdir -p "$BIN_DIR"; } && run ln -sf "$target" "$link"; then
    :
  else
    linked=0
    note "Could not link ${link} to ${target}. Run Orange as ${target}, or make the link yourself: ln -sf ${target} ${link}" \
      "无法创建链接 ${link} -> ${target}。请用 ${target} 运行 Orange，或者自行创建链接：ln -sf ${target} ${link}"
  fi
else
  note "${link} exists and is not Orange's link, so it was left alone. Orange is ${target}." \
    "${link} 已存在且不是 Orange 的链接，未做改动。Orange 位于 ${target}。"
fi

if [ "$dry_run" = 1 ]; then
  msg "Dry run: nothing was downloaded or installed." "演练模式：没有下载或安装任何东西。"
  exit 0
fi

# ------------------------------------------------------------------- remember the installation
toml_text() { printf '%s' "$1" | tr -d '"\\\r\n'; }
rememberable() { # rememberable URL -> URL, or nothing if it carries a user name or password
  if [ -n "$1" ] && has_credentials "$1"; then return 0; fi
  printf '%s' "$1"
}
installed="$("$ENV_DIR/bin/orange" --version 2>/dev/null | awk '{print $2; exit}')"
installed="${installed:-$ORANGE_VERSION}"
write_record() {
  uv_ver="$("$UV" --color never --version 2>/dev/null | awk '{print $2}')"
  rec_mirror="$mirror"
  if [ "$rec_mirror" = none ]; then rec_mirror=""; fi
  rec_source="$source_arg"
  if [ -n "$source_dir" ]; then rec_source="$source_dir"; fi
  skipped=""
  for value in "$pypi_mirror" "$python_mirror" "$uv_mirror"; do
    if [ -n "$value" ] && has_credentials "$value"; then skipped=1; fi
  done
  # Called as `write_record || note …`, so `set -e` does not apply in here: every step checks its status.
  mkdir -p "$RUNTIME_DIR" || return 1
  rec_tmp="$RUNTIME_DIR/.install.toml.$$"
  {
    echo "# Written by Orange's install.sh after a successful installation. Its next run uses the mirror"
    echo "# settings below again when it gets no mirror option (--mirror none drops them), and"
    echo "# \`orange self update\` repeats them. No secrets: URLs with a user name or password are left out."
    echo "schema_version = 1"
    echo "orange_version = \"$(toml_text "$installed")\""
    echo "installed_at = \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\""
    echo "source_kind = \"$kind\""
    echo "source = \"$(toml_text "$(rememberable "$rec_source")")\""
    echo "layout = \"env\""
    echo "env_dir = \"$(toml_text "$ENV_DIR")\""
    echo "bin_dir = \"$(toml_text "$BIN_DIR")\""
    echo "python = \"$(toml_text "$ORANGE_PYTHON")\""
    echo "uv_version = \"$(toml_text "$uv_ver")\""
    echo "uv_origin = \"$uv_origin\""
    echo "mirror = \"$rec_mirror\""
    echo "pypi_mirror = \"$(rememberable "$pypi_mirror")\""
    echo "python_mirror = \"$(rememberable "$python_mirror")\""
    echo "uv_mirror = \"$(rememberable "$uv_mirror")\""
  } >"$rec_tmp" || { rm -f "$rec_tmp"; return 1; }
  mv "$rec_tmp" "$RECORD" || { rm -f "$rec_tmp"; return 1; }
  if [ -n "$skipped" ]; then
    note "A mirror URL with a user name or password was used but not written to ${RECORD}." \
      "带用户名或密码的镜像地址只用于本次安装，没有写入 ${RECORD}。"
  fi
}
write_record || note "Could not write ${RECORD}; the mirror settings will not be remembered." \
  "无法写入 ${RECORD}，镜像设置不会被记住。"

# ------------------------------------------------------------------------------------ 6. next steps
on_path=0
case ":$PATH:" in *":$BIN_DIR:"*) on_path=1 ;; esac
command_name="orange"
if [ "$linked" = 0 ]; then command_name="$target"; fi

path_hint() {
  if [ "$on_path" = 0 ] && [ "$linked" = 1 ]; then
    echo
    msg "${BIN_DIR} is not on your PATH. Add this line to ~/.zshrc or ~/.bashrc, then open a new terminal:" \
      "${BIN_DIR} 不在 PATH 中。请把下面这行加入 ~/.zshrc 或 ~/.bashrc，然后打开新的终端："
    # shellcheck disable=SC2016 # $PATH is printed as written, for the user's shell profile
    printf '  export PATH="%s:$PATH"\n' "$BIN_DIR"
  fi
}

echo
if [ -n "$previous" ]; then
  # an upgrade (or a reinstall): no tutorial, what changed and what to run next
  msg "Orange ${previous} -> ${installed}: installed in ${ENV_DIR} (command: ${command_name})." \
    "Orange ${previous} -> ${installed}：已安装到 ${ENV_DIR}（命令：${command_name}）。"
  path_hint
  # `orange self update` runs this installer: it stopped the server before and migrates right after
  if [ "${ORANGE_INSTALL_CALLER:-}" = orange-self-update ]; then exit 0; fi
  echo
  msg "If an Orange server is running, stop it (orange server stop); it starts with the new version on the next command." \
    "如果 Orange 服务正在运行，请先停止（orange server stop）；下次运行命令时它会以新版本启动。"
  msg "Then run \"orange migrate --all\": it backs up each workspace before it migrates one in an older format. (orange self update does both for you.)" \
    "然后运行 \"orange migrate --all\"：它会先备份每个工作空间，再迁移格式较旧的工作空间。（orange self update 会替你完成这两步。）"
  exit 0
fi

if [ "$lang" = zh ]; then
  cat <<EOF
Orange 已安装：${link}（环境：${ENV_DIR}）
EOF
  path_hint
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

Orange 不会自动更新。需要时运行 orange self check 检查新版本，orange self update 更新（先备份，再安装，最后迁移工作空间）。
卸载：删除 ${RUNTIME_DIR} 和 ${link}（~/.orange 里的其他内容是你的设置和数据）。
EOF
else
  cat <<EOF
Orange is installed: ${link} (environment: ${ENV_DIR})
EOF
  path_hint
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

Orange never updates itself. Run "orange self check" to look for a new version and "orange self update" to
update (it backs up first, then installs, then migrates your workspaces).
Uninstall: remove ${RUNTIME_DIR} and ${link} (the rest of ~/.orange holds your settings and data).
EOF
fi
