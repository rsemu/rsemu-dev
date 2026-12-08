#!/bin/sh
# Push rsemu-<crate> to github.com/rsemu/rsemu-<crate> (master).
# Usage: push.sh [-f] CRATE...   (-f: the extraction was redone; replace the history)
cd "$(dirname "$0")/../.."
force=
[ "$1" = "-f" ] && { force=--force; shift; }
for c in "$@"; do
  (
    cd "rsemu-$c" || exit 1
    git remote get-url origin >/dev/null 2>&1 || git remote add origin "git@github.com:rsemu/rsemu-$c.git"
    git push -q $force -u origin master 2>&1 | grep -v '^remote:' ; echo "$c: pushed $(git rev-parse --short HEAD)"
  )
done
