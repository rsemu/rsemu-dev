#!/bin/sh
# The local gate a crate passes before it is pushed: what CI runs, minus the
# cross targets. Usage: check.sh CRATE...   Logs go to work/check-<crate>.log.
. "$(dirname "$0")/base.sh"
mkdir -p work || exit 1
export CARGO_TARGET_DIR="${CARGO_TARGET_DIR:-$PWD/target}" CARGO_INCREMENTAL=0 RUSTFLAGS="-D warnings"
rc=0
for c in "$@"; do
  log="$PWD/work/check-$c.log"
  (
    enter_checkout "$c"
    set -e
    cargo fmt --check
    cargo clippy -q --all-targets --all-features -- -D warnings
    cargo clippy -q --all-targets --no-default-features -- -D warnings
    cargo build -q --no-default-features
    nsf=$(sed -n 's/^      no-std-features: //p' .github/workflows/ci.yml)
    cargo test -q --no-default-features --features "$nsf"
    cargo test -q --all-features
    cargo test -q
  ) > "$log" 2>&1
  r=$?
  if [ $r -eq 0 ]; then echo "$c: ok"; else echo "$c: FAILED (see $log)"; rc=1; fi
done
exit $rc
