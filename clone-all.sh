#!/bin/sh
# Clone or update every rsemu crate in DIR (default: this repo's crates/)
# and point Cargo at the local checkouts. Usage: clone-all.sh [--shallow] [DIR]
set -e
here=$(CDPATH= cd "$(dirname "$0")" && pwd)
shallow=false
if [ "${1:-}" = --shallow ]; then
  shallow=true
  shift
fi
dir=${1:-${RSEMU_SPLIT:-$here/crates}}
set --
if "$shallow"; then
  set -- --depth 1
fi
# The org repo supplies ../.github/scripts/fetch-testdata.sh to each crate.
for c in $(sed -n 's/^\[crates\."\(rsemu-[a-z0-9-]*\)"\]$/\1/p' "$here/crates.toml") rsemu .github; do
  if [ -e "$dir/$c/.git" ]; then
    git -C "$dir/$c" pull -q --ff-only || echo "$c: not fast-forwarded, left as is"
  else
    git clone -q "$@" "git@github.com:rsemu/$c.git" "$dir/$c"
  fi
done
mkdir -p "$dir/.cargo"
"$here/gen-patch.py" --path "$dir" > "$dir/.cargo/config.toml"
echo "patched $(grep -c ' = { path' "$dir/.cargo/config.toml") crates in $dir/.cargo/config.toml"
