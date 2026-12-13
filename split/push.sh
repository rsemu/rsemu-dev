#!/bin/sh
# Push rsemu-<crate> to github.com/rsemu/rsemu-<crate> (master).
# Usage: push.sh [-f] CRATE...   (-f: the extraction was redone; replace the history)
set -e
. "$(dirname "$0")/base.sh"
force=
[ "$1" = "-f" ] && { force=--force; shift; }
for c in "$@"; do
  (
    enter_checkout "$c"
    git remote get-url origin >/dev/null 2>&1 || git remote add origin "git@github.com:rsemu/rsemu-$c.git"
    git push -q $force -u origin master
    echo "$c: pushed $(git rev-parse --short master)"
  )
done
