#!/usr/bin/env bash
# Decompiler toolchain for the Feiyu Android apps: a JDK in the `dev` toolbox
# (lands in the container's own /usr, not the host image) plus jadx unpacked
# under env/jadx (gitignored). Idempotent.
set -euo pipefail
TB=dev
JADX=1.5.6
HERE="$(cd "$(dirname "$0")" && pwd)"
toolbox list -c 2>/dev/null | grep -qw "$TB" || { echo "no '$TB' toolbox"; exit 1; }
toolbox run -c "$TB" bash -c 'command -v java >/dev/null' 2>/dev/null \
  || toolbox run -c "$TB" sudo dnf install -y java-latest-openjdk-headless
if [ ! -x "$HERE/jadx/bin/jadx" ]; then
  mkdir -p "$HERE/jadx"
  curl -sSL -o "$HERE/jadx.zip" "https://github.com/skylot/jadx/releases/download/v$JADX/jadx-$JADX.zip"
  unzip -q -o "$HERE/jadx.zip" -d "$HERE/jadx" && rm "$HERE/jadx.zip"
fi
toolbox run -c "$TB" "$HERE/jadx/bin/jadx" --version
