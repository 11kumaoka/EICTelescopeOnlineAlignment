#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
bash environment/run.sh bash -ec '
  src=$(root-config --prefix)/share/root/js
  dst=external/jsroot-7.10.1
  echo "9b249e68171cea7018377f195670ddf559aeb45144e1df190e7059d5e167dda8  $src/build/jsroot.js" | sha256sum -c -
  mkdir -p "$dst"
  cp "$src/build/jsroot.js" "$src/LICENSE" "$dst/"
'
