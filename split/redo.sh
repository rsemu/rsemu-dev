#!/bin/sh
# Re-extract the named crates from scratch (removes the checkout first).
set -e
. "$(dirname "$0")/base.sh"
if [ ! -f "${RSEMU_MONO:-$PWD/mono}/scripts/split-cratemap.py" ]; then
  echo "Set RSEMU_MONO to a pre-split monolith checkout before re-extracting crates." >&2
  exit 1
fi
for c in "$@"; do rm -rf "rsemu-$c" "rsemu-$c.tmp"; done
python3 "$split_dir/extract.py" "$@" 2>&1 | grep -v 'NOTICE\|in the manual\|(was \|New history\|Completely'
# Reapply the hand-made follow-up commits recorded for each crate.
for c in "$@"; do
  d="$split_dir/fixes/$c"
  if [ -d "$d" ] && ls "$d"/*.patch >/dev/null 2>&1; then
    (enter_checkout "$c" && git am -q --3way "$d"/*.patch) || { echo "FIXES FAILED for $c"; exit 1; }
  fi
done
