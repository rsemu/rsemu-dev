#!/bin/sh
# Apply the mechanical non_exhaustive fixes to a crate until they stop
# finding anything, then commit them.   Usage: autofix.sh CRATE...
cd "$(dirname "$0")/../.."
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/target}" CARGO_INCREMENTAL=0
here="$PWD/rsemu-dev/split"
for c in "$@"; do
  (
    cd "rsemu-$c" || exit 1
    for i in 1 2 3 4; do
      a=$(python3 "$here/fix_nonexhaustive.py" --all-features --all-targets 2>/dev/null | grep -o '^[0-9]*')
      b=$(python3 "$here/fix_literals.py" --all-features --all-targets 2>&1 >/dev/null | grep -o '^[0-9]* literals' | grep -o '^[0-9]*')
      [ "${a:-0}" = 0 ] && [ "${b:-0}" = 0 ] && break
    done
    cargo fmt
    if ! git diff --quiet; then
      git commit -qam "fix: matches and literals over other crates' non-exhaustive types

Inside the monolith #[non_exhaustive] bound nothing; split, it does. A
match over another crate's enum gets a wildcard arm (every variant that
exists is still matched above it), and a struct literal or struct-update
expression becomes the type's with_* builders.

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
      echo "$c: autofix committed"
    else
      echo "$c: nothing to fix"
    fi
  )
done
