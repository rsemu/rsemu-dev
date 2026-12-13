#!/bin/sh
# Record the commits after the generated one in rsemu-<crate> as patches that
# redo.sh reapplies after a fresh extraction.
set -e
. "$(dirname "$0")/base.sh"
for c in "$@"; do
  enter_checkout "$c"
  base=$(git log --format=%H --grep='is a crate of its own' -1)
  [ -n "$base" ] || { echo "$c: no extraction commit found" >&2; exit 1; }
  d="$split_dir/fixes/$c"
  rm -rf "$d"; mkdir -p "$d"
  git format-patch -q -o "$d" "$base..HEAD"
  echo "$c: $(ls "$d" | wc -l) patches"
done
