#!/bin/sh
# Record the commits after the generated one in rsemu-<crate> as patches that
# redo.sh reapplies after a fresh extraction.
set -e
cd "$(dirname "$0")/../.."
for c in "$@"; do
  d="rsemu-dev/split/fixes/$c"
  rm -rf "$d"; mkdir -p "$d"
  base=$(git -C "rsemu-$c" log --format=%H --grep='is a crate of its own' -1)
  git -C "rsemu-$c" format-patch -q -o "$PWD/$d" "$base..HEAD"
  echo "$c: $(ls "$d" | wc -l) patches"
done
