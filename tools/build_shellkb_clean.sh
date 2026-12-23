#!/usr/bin/env bash
# The shell knowledge base, generated in a clean Ubuntu container from a
# declared package list, never from the machine this runs on.
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
IMAGE=ubuntu:24.04
PACKAGES=(
  bash man-db manpages command-not-found ca-certificates
  coreutils findutils grep sed gawk diffutils patch file less tree
  tar gzip bzip2 xz-utils zstd zip unzip p7zip-full rsync
  curl wget openssh-client dnsutils iproute2 iputils-ping
  netcat-openbsd traceroute
  git gh python3 python3-pip python3-venv
  make gcc g++ cmake pkg-config gdb strace ltrace lsof
  procps psmisc htop tmux screen vim nano sqlite3 jq ripgrep fd-find
  shellcheck bc nodejs npm golang-go rustc cargo default-jdk-headless
  ffmpeg imagemagick pandoc docker.io
  xclip xsel wl-clipboard bubblewrap zenity
)
OUT=$(mktemp -d)
trap 'rm -rf "$OUT"' EXIT
docker run --rm \
  -e DEBIAN_FRONTEND=noninteractive \
  -e SHELLKB_SOURCE="clean $IMAGE, tools/build_shellkb_clean.sh" \
  -v "$ROOT/tools/build_shellkb.py:/kb/build_shellkb.py:ro" \
  -v "$OUT:/out" \
  "$IMAGE" bash -euo pipefail -c '
    rm -f /etc/dpkg/dpkg.cfg.d/excludes
    apt-get update -qq
    dpkg-query -W -f "\${binary:Package}\n" \
      | xargs apt-get install -y -qq --reinstall >/dev/null
    apt-get install -y -qq --no-install-recommends "$@" >/dev/null
    apt-get update -qq
    if [ -e /usr/bin/man.REAL ]; then
      rm -f /usr/bin/man
      dpkg-divert --quiet --remove --rename /usr/bin/man
    fi
    man bash 2>/dev/null | grep -q "CONDITIONAL EXPRESSIONS" || { echo "man bash does not read"; exit 1; }
    mandb -q
    python3 /kb/build_shellkb.py /out/shell.json.gz
    chown "'"$(id -u):$(id -g)"'" /out/shell.json.gz
  ' _ "${PACKAGES[@]}"
cp "$OUT/shell.json.gz" "$ROOT/src/yvsai/data/shell.json.gz"
echo "wrote src/yvsai/data/shell.json.gz"
