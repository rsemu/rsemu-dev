#!/bin/sh
# Offline smoke test. Run with sh tests/setup.sh from a checkout of rsemu-dev.
set -eu
CDPATH=
root=$(cd "$(dirname "$0")/.." && pwd)
tmp=$(mktemp -d "${TMPDIR:-/tmp}/rsemu-setup.XXXXXXXX")
tmp=$(cd "$tmp" && pwd)
trap 'rm -rf "$tmp"' EXIT
cd "$tmp"
dev="$PWD/renamed checkout"
unset RSEMU_SPLIT

# Use local Git repositories for both the initial clones and the update.
export GIT_ALLOW_PROTOCOL=file GIT_CONFIG_GLOBAL="$PWD/gitconfig" GIT_CONFIG_NOSYSTEM=1
git config --file "$GIT_CONFIG_GLOBAL" "url.file://$PWD/org/.insteadOf" git@github.com:rsemu/
git config --file "$GIT_CONFIG_GLOBAL" user.name Test
git config --file "$GIT_CONFIG_GLOBAL" user.email test@example.invalid
git init -q "$dev"
cp "$root/clone-all.sh" "$root/gen-patch.py" "$root/.gitignore" "$dev/"
mkdir "$dev/split"
cp "$root/split/base.sh" "$root/split/check.sh" "$root/split/push.sh" "$root/split/savefix.sh" "$dev/split/"
printf '[crates."rsemu-core"]\ndeps = []\n' > "$dev/crates.toml"
git init -q org/rsemu-core.git
touch org/rsemu-core.git/Cargo.toml
git -C org/rsemu-core.git add Cargo.toml
git -C org/rsemu-core.git commit -qm 'build: rsemu-core is a crate of its own'
git clone -q --bare org/rsemu-core.git org/.github.git
git clone -q --bare org/rsemu-core.git org/rsemu.git

check_layout() {
  test -d "$1/.github/.git"
  test -d "$1/rsemu-core/.git"
  test -d "$1/rsemu/.git"
  if grep -q "^rsemu =" "$1/.cargo/config.toml"; then exit 1; fi
  grep -Fxq "rsemu-core = { path = \"$1/rsemu-core\" }" "$1/.cargo/config.toml"
}

"$dev/clone-all.sh"
check_layout "$dev/crates"
test ! -e .cargo
git -C "$dev" check-ignore -q crates/rsemu-core
echo '# update' >> org/rsemu-core.git/Cargo.toml
git -C org/rsemu-core.git commit -qam update
"$dev/clone-all.sh"
test "$(git -C "$dev/crates/rsemu-core" rev-parse HEAD)" = "$(git -C org/rsemu-core.git rev-parse HEAD)"
mkdir "$dev/crates/rsemu-partial"
if "$dev/split/savefix.sh" partial 2>error.log; then exit 1; fi
grep -q 'missing its own Git checkout' error.log

export RSEMU_SPLIT="$PWD/other base"
"$dev/clone-all.sh"
check_layout "$RSEMU_SPLIT"
"$dev/clone-all.sh" explicit
check_layout "$PWD/explicit"
"$dev/clone-all.sh" --shallow shallow
check_layout "$PWD/shallow"
test "$(git -C shallow/rsemu-core rev-parse --is-shallow-repository)" = true
test "$(git -C explicit/rsemu-core rev-parse --is-shallow-repository)" = false
"$dev/split/check.sh"
test -d "$RSEMU_SPLIT/work"
test ! -e "$dev/crates/work"
"$dev/split/savefix.sh" core
test -f "$dev/split/fixes/core/0001-update.patch"

# A failed push must propagate to the caller.
git -C "$RSEMU_SPLIT/rsemu-core" remote set-url origin "$tmp/no-such-repository"
if "$dev/split/push.sh" core >push.log 2>&1; then exit 1; fi
if grep -q 'core: pushed' push.log; then exit 1; fi
