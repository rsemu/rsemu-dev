#!/bin/sh
# Clone (or update) every rsemu crate side by side in DIR, next to this
# checkout by default, and write DIR/.cargo/config.toml so each crate builds
# against its local siblings.   Usage: clone-all.sh [DIR]
set -e
here=$(cd "$(dirname "$0")" && pwd)
dir=${1:-$(dirname "$here")}
for c in $(sed -n 's/^\[crates\."\(rsemu-[a-z0-9-]*\)"\]$/\1/p' "$here/crates.toml"); do
  if [ -d "$dir/$c/.git" ]; then
    git -C "$dir/$c" pull -q --ff-only || echo "$c: not fast-forwarded, left as is"
  else
    git clone -q "git@github.com:rsemu/$c.git" "$dir/$c"
  fi
done
mkdir -p "$dir/.cargo"
"$here/gen-patch.py" --path "$dir" > "$dir/.cargo/config.toml"
echo "patched $(grep -c ' = { path' "$dir/.cargo/config.toml") crates in $dir/.cargo/config.toml"
