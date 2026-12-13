# rsemu-dev

Use this repository as the base for working across [rsemu](https://github.com/rsemu)
crates. Each crate has its own Git repository and declares its dependencies
by crates.io version. There is no shared Cargo workspace.

## Getting started

With Git, GitHub SSH access, Python 3 and Rust installed, run these commands
from the root of this checkout.

```sh
./clone-all.sh
(cd crates/rsemu-bus && cargo test --all-features)
```

`clone-all.sh` clones the 44 family repositories listed in `crates.toml`
under `crates/`, the CLI under `crates/rsemu/` and the shared scripts under
`crates/.github/`. Run it again to
fast-forward existing checkouts and regenerate `crates/.cargo/config.toml`.
This repository ignores `crates/`. Commit changes from inside each checkout.

The split is complete. Make library changes in the crate that owns the
implementation. Use `crates/rsemu/` for the CLI, WebAssembly, catalog
composition and integration tests. The [documentation index](https://github.com/rsemu/rsemu/blob/master/docs/README.md)
maps topics to repositories. Once a family release is published, update its
version in consumers that need the change.

**Run Cargo inside the crate directory** so it picks up the local overrides.
Cargo looks for configuration starting at the working directory, even when
you pass `--manifest-path`. To run the local checks from this repository's
root, use `./split/check.sh bus core`. Logs go to `crates/work/`.

To use existing checkouts elsewhere, set `RSEMU_SPLIT` to their absolute
parent directory before running `./clone-all.sh` and the `split/` tools.
An explicit `./clone-all.sh DIR` overrides that setting for one invocation.
The script writes `DIR/.cargo/config.toml`, which applies to all projects
under `DIR`.

## Tools

* `crates.toml` — every crate, in topological order (each after everything it
  depends on), with its rsemu dependencies. It is also the order in which the
  first releases are merged.
* `gen-patch.py` writes a `[patch.crates-io]` table. Run
  `./gen-patch.py --path crates > crates/.cargo/config.toml` to refresh
  local paths without pulling. The shared CI uses published crates.
* `split/check.sh` runs local checks for the named family crates.
* `sh tests/setup.sh` checks the checkout layout and updates offline using
  temporary Git repositories.
* `python3 tests/readmes.py` runs the family README examples against
  published packages in separate temporary projects. This check needs
  Python 3.11 or later. Pass package names to check a subset, for example
  `python3 tests/readmes.py rsemu-core rsemu-dev-stm32`.

## Historical migration tools

The scripts under `split/` preserve the [extraction process](https://github.com/rsemu/rsemu/blob/master/docs/split/design.md).
All entries in `split/synced.toml` are marked `moved`, so `split/sync.py`
skips them. To reproduce the extraction, use a separate `RSEMU_SPLIT`
directory and point `RSEMU_MONO` at a pre-split checkout. `split/redo.sh`
deletes the selected checkouts before applying the patches in `split/fixes/`.

MIT.
