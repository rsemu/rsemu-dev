# Sourced by the split tools. Keep the scripts and their patches anchored to
# this checkout even when the crates live in a separate directory.
CDPATH=
split_dir=$(cd "$(dirname "$0")" && pwd) || exit 1
cd "${RSEMU_SPLIT:-$split_dir/../crates}" || exit 1
export RSEMU_SPLIT="$PWD"

# Without its own .git, a partial checkout would run Git commands on rsemu-dev.
enter_checkout() {
  cd "$RSEMU_SPLIT/rsemu-$1" || exit 1
  if [ ! -e .git ]; then
    echo "$PWD is missing its own Git checkout" >&2
    exit 1
  fi
}
