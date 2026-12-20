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

`clone-all.sh` clones the 46 family repositories listed in `crates.toml`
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

## Checking a change across crates

Run `dev.py` with Python 3.11 or newer from this checkout. It reads the
manifests in `crates/` or `RSEMU_SPLIT` and runs Cargo in each package.

```sh
./dev.py audit
./dev.py test --plan cpu-sm83
./dev.py test --check core float
./dev.py test cpu-sm83
```

`audit` checks dependency order and direct dependencies against
`crates.toml`. It asks Cargo to resolve all features and reports any
sibling selected from the registry, the wrong checkout or a different
version. As with other Cargo commands, this can update local lockfiles.

`test` accepts short or full package names and includes downstream
packages, including the CLI. For example, changing `cpu-sm83` selects
the CPU, the Game Boy device crate and the CLI. Optional, build and
target-specific dependencies count. A test-only dependency adds the
package whose tests use it and stops there.

Use `--plan` to list those packages without invoking Cargo. Otherwise the
tool audits that selection and runs `cargo test --all-features`, or
`cargo check --all-targets --all-features` with `--check`. Builds share
`crates/target` unless you set `CARGO_TARGET_DIR`. Cargo may warn about
unused patches for packages outside the current dependency graph.

## Integration CI

[Cross-crate integration](https://github.com/rsemu/rsemu-dev/actions/workflows/integration.yml)
runs on pull requests, pushes to `master` and every day at 17:23 UTC.
It checks the setup scripts, clones the public repositories with
`./clone-all.sh --shallow`, and records the commits in the job log.
The build checks every target with all features, runs frontend tests
against local siblings and exercises each family README against both
the checkouts and crates.io.

Use **Run workflow** to test specific packages and their consumers.
Enter space-separated names such as `cpu-sm83 dev-nes`. Every run still
checks the full dependency graph. The individual repositories keep
testing their own releases against crates.io independently.

## Tracking releases

With an authenticated GitHub CLI, run `./dev.py releases` for the latest
GitHub releases, master CI and open release-plz PRs. This read-only
command also works before cloning the crates. Limit it to a few packages
or request JSON with links and commit IDs.

```sh
./dev.py releases core dev-usb rsemu
./dev.py releases --json
```

`outdated` means the release commit is based on an older revision of
master. Wait for release-plz to update it. `review diff` means both CI
summaries are green and GitHub reports a clean merge. Check the version,
changelog and individual jobs before merging, then confirm publication
on crates.io.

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
* `python3 -m unittest discover -s tests` checks the development tools offline.
* `python3 tests/readmes.py` runs the family README examples against
  published packages in separate temporary projects. This check needs
  Python 3.11 or later. Pass package names to check a subset, for example
  `python3 tests/readmes.py rsemu-core rsemu-dev-stm32`. Before publishing,
  use `python3 tests/readmes.py --local` to run the same examples against
  your checkouts and catch any fallback to published siblings.

## Historical migration tools

The scripts under `split/` preserve the [extraction process](https://github.com/rsemu/rsemu/blob/master/docs/split/design.md).
All entries in `split/synced.toml` are marked `moved`, so `split/sync.py`
skips them. To reproduce the extraction, use a separate `RSEMU_SPLIT`
directory and point `RSEMU_MONO` at a pre-split checkout. `split/redo.sh`
deletes the selected checkouts before applying the patches in `split/fixes/`.

MIT.
