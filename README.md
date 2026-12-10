# rsemu-dev

Co-development tooling for the rsemu crates. Not published.

rsemu is split into one crate per family, each in its own repository under
[github.com/rsemu](https://github.com/rsemu), with **no Cargo workspace**: the
crates depend on each other by crates.io version (`version = "0.1"`). This
repository is what makes working across them pleasant anyway.

* `crates.toml` — every crate, in topological order (each after everything it
  depends on), with its rsemu dependencies. It is also the order in which the
  first releases are merged.
* `clone-all.sh [DIR]` — clone or update every crate side by side, then write
  `DIR/.cargo/config.toml`.
* `gen-patch.py` — writes a `[patch.crates-io]` table:
  * `--path DIR`: every rsemu crate checked out in `DIR` (local work). Cargo
    reads `.cargo/config.toml` from each parent directory, so one file above
    the checkouts patches all of them and nothing is committed in the crates.
  * `--git --unpublished --manifest Cargo.toml`: the crate's rsemu
    dependencies that are not on crates.io yet, from their git repositories.
    CI runs this (through `rsemu/.github`'s `patch` action) so a crate builds
    before its dependencies are published; once they are, the table is empty.
* `split/` — the scripts that extracted the crates from the rsemu monolith
  (docs/split/design.md, Phase B in rsemu): `extract.py` (filter-repo plus the
  standalone-crate commit), `redo.sh` / `savefix.sh` (re-extract from a newer
  monolith and reapply the hand-made follow-up commits kept in
  `split/fixes/`), `check.sh` (the local gate), `fix_nonexhaustive.py`.
* `split/sync.py [CRATE...]` — replay the monolith's commits since each
  crate's last-synced point into the side-by-side checkouts, one crate commit
  per monolith commit that changes the crate (same author, date and message,
  plus a `Monolith-Commit:` trailer). A change is what `extract.py` would
  generate before and after the commit, merged three-way, so the source
  rewrites, the crate root and the generated `Cargo.toml` follow; a conflict
  stops that crate and is reported. `split/synced.toml` records how far each
  crate was synced. Then `split/check.sh` and `split/push.sh`. See the
  script's docstring for the options.

MIT.
