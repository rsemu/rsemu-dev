#!/bin/sh
# Re-extract the named crates from scratch (removes the checkout first).
set -e
cd "$(dirname "$0")/../.."
for c in "$@"; do rm -rf "rsemu-$c" "rsemu-$c.tmp"; done
python3 rsemu-dev/split/extract.py "$@" 2>&1 | grep -v 'NOTICE\|in the manual\|(was \|New history\|Completely'
# Reapply the hand-made follow-up commits recorded for each crate.
for c in "$@"; do
  d="rsemu-dev/split/fixes/$c"
  if [ -d "$d" ] && ls "$d"/*.patch >/dev/null 2>&1; then
    (cd "rsemu-$c" && git am -q --3way ../"$d"/*.patch) || { echo "FIXES FAILED for $c"; exit 1; }
  fi
done
