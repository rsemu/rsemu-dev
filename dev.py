#!/usr/bin/env python3
"""Check the split repositories together, using their own Cargo manifests."""

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib


ROOT = Path(__file__).resolve().parent


@dataclass
class Package:
    path: Path
    version: str
    normal: set[str]
    dev: set[str]


def packages(base, manifest):
    """Read the actual edges, including target-specific and optional dependencies."""
    result = {}
    for name in [*manifest, "rsemu"]:
        directory = (base / name).resolve()
        data = tomllib.loads((directory / "Cargo.toml").read_text(encoding="utf-8"))
        if data["package"]["name"] != name:
            raise ValueError(f"{directory}: expected package {name}")
        normal, dev = set(), set()
        for group in [data, *data.get("target", {}).values()]:
            for kind in ("dependencies", "build-dependencies", "dev-dependencies"):
                for key, spec in group.get(kind, {}).items():
                    dep = spec.get("package", key) if isinstance(spec, dict) else key
                    if dep.startswith("rsemu-") or dep == "rsemu":
                        if dep not in manifest:
                            raise ValueError(f"{name}: unexpected sibling {dep}")
                        (dev if kind == "dev-dependencies" else normal).add(dep)
        result[name] = Package(directory, data["package"]["version"], normal, dev)
    return result


def affected(graph, changed):
    """Dev-dependencies are built only for the package under test."""
    production = set(changed)
    while True:
        next_layer = {n for n, p in graph.items() if p.normal & production} - production
        if not next_layer:
            break
        production.update(next_layer)
    return [n for n, p in graph.items() if n in production or p.dev & production]


def check_resolution(name, graph):
    """Let Cargo evaluate version ranges, features, patches and lockfile selection."""
    pkg = graph[name]
    result = subprocess.run(
        ["cargo", "metadata", "--format-version", "1", "--all-features"],
        cwd=pkg.path, text=True, capture_output=True,
    )
    if result.returncode:
        return [f"{name}: cargo metadata failed\n{result.stderr.rstrip()}"]
    data = json.loads(result.stdout)
    errors = []
    seen = set()
    for entry in data["packages"]:
        dep = entry["name"]
        if dep not in graph:
            continue
        seen.add(dep)
        resolved = Path(entry["manifest_path"]).resolve().parent
        expected = graph[dep]
        if resolved != expected.path or entry["version"] != expected.version:
            source = entry["source"] or resolved
            errors.append(
                f"{name}: resolved {dep} {entry['version']} from {source}, "
                f"expected {expected.version} at {expected.path}"
            )
    for dep in sorted((pkg.normal | pkg.dev) - seen):
        errors.append(f"{name}: {dep} is missing from the all-feature resolution")
    return errors


def audit(graph, manifest, names):
    errors = []
    earlier = set()
    for name in graph:
        if name in manifest and name in names:
            actual = graph[name].normal
            listed = set(manifest[name]["deps"])
            if actual != listed:
                errors.append(f"{name}: update crates.toml for {sorted(actual ^ listed)}")
            if not actual <= earlier:
                errors.append(f"{name}: must follow {sorted(actual - earlier)} in crates.toml")
        earlier.add(name)
    for name in names:
        errors.extend(check_resolution(name, graph))
    if errors:
        raise ValueError("\n".join(errors))
    print(f"Verified local dependencies for {len(names)} packages.", flush=True)


def test(graph, names, target, check_only):
    env = os.environ.copy()
    env["CARGO_TARGET_DIR"] = str(Path(env.get("CARGO_TARGET_DIR") or target).resolve())
    env.setdefault("CARGO_INCREMENTAL", "0")
    args = ["check", "--all-targets"] if check_only else ["test"]
    failed = []
    for name in names:
        print(f"== {name} ==", flush=True)
        result = subprocess.run(
            ["cargo", *args, "--all-features"], cwd=graph[name].path, env=env,
        )
        if result.returncode:
            failed.append(name)
    if failed:
        raise ValueError(f"Failed packages: {', '.join(failed)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit", help="verify the manifest and Cargo's local resolution")
    tests = commands.add_parser("test", help="test the named packages and their consumers")
    tests.add_argument("packages", nargs="+", metavar="PACKAGE")
    mode = tests.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="print affected packages only")
    mode.add_argument("--check", action="store_true", help="compile all targets without running tests")
    args = parser.parse_args()
    base = Path(os.environ.get("RSEMU_SPLIT") or ROOT / "crates").resolve()
    manifest = tomllib.loads((ROOT / "crates.toml").read_text(encoding="utf-8"))["crates"]
    graph = packages(base, manifest)
    if args.command == "audit":
        audit(graph, manifest, graph)
        return
    selected = [n if n in graph else f"rsemu-{n}" for n in args.packages]
    for name in selected:
        if name not in graph:
            parser.error(f"unknown package {name}")
    names = affected(graph, selected)
    if args.plan:
        print(*names, sep="\n")
        return
    audit(graph, manifest, names)
    test(graph, names, base / "target", args.check)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError) as error:
        sys.exit(str(error))
