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


RELEASE_FIELDS = """
    defaultBranchRef {
        name target { oid ... on Commit { statusCheckRollup { state } } }
    }
    latestRelease { tagName }
    pullRequests(first: 10, states: OPEN, baseRefName: "master") {
        pageInfo { hasNextPage }
        nodes {
            url number title headRefName headRefOid baseRefOid isDraft
            isCrossRepository reviewDecision mergeStateStatus
            commits(last: 1) { nodes { commit {
                statusCheckRollup { state }
                parents(first: 1) { nodes { oid } }
            } } }
        }
    }
"""


def release_status(name, repo):
    """Report CI for the current commit, without inferring release readiness."""
    branch = repo["defaultBranchRef"]
    if branch["name"] != "master":
        raise ValueError(f"{name}: unexpected default branch {branch['name']}")
    master = branch["target"]
    row = {
        "package": name, "release": (repo["latestRelease"] or {}).get("tagName"),
        "master": master["oid"], "master_ci": (master["statusCheckRollup"] or {}).get("state"),
        "pr": None, "head": None, "pr_ci": None, "title": None, "url": None,
    }
    pulls = repo["pullRequests"]
    candidates = [
        p for p in pulls["nodes"]
        if not p["isCrossRepository"] and p["headRefName"].startswith("release-plz-")
    ]
    if pulls["pageInfo"]["hasNextPage"] or len(candidates) > 1:
        return dict(row, status="inspect PR list")
    if not candidates:
        return dict(row, status="no release PR")
    pr = candidates[0]
    commit = pr["commits"]["nodes"][0]["commit"]
    parents = commit["parents"]["nodes"]
    row.update(pr=pr["number"], title=pr["title"], head=pr["headRefOid"], url=pr["url"],
               pr_ci=(commit["statusCheckRollup"] or {}).get("state"))
    if pr["baseRefOid"] != master["oid"] or not parents or parents[0]["oid"] != master["oid"]:
        status = "outdated"
    elif pr["isDraft"]:
        status = "draft"
    elif pr["reviewDecision"] not in (None, "APPROVED"):
        status = pr["reviewDecision"].lower().replace("_", " ")
    elif {row["master_ci"], row["pr_ci"]} & {"ERROR", "FAILURE"}:
        status = "CI failed"
    elif row["master_ci"] != "SUCCESS" or row["pr_ci"] != "SUCCESS":
        status = "awaiting CI"
    elif pr["mergeStateStatus"] != "CLEAN":
        status = pr["mergeStateStatus"].lower()
    else:
        status = "review diff"
    return dict(row, status=status)


def releases(names, as_json):
    rows = []
    for start in range(0, len(names), 10):
        batch = names[start:start + 10]
        query = "query {\n" + "\n".join(
            f'r{i}: repository(owner: "rsemu", name: {json.dumps(name)}) {{ {RELEASE_FIELDS} }}'
            for i, name in enumerate(batch)
        ) + "\n}"
        response = subprocess.run(
            ["gh", "api", "graphql", "-f", "query=" + query], capture_output=True, text=True,
        )
        if response.returncode:
            raise ValueError(response.stderr.strip() or "gh api graphql failed")
        data = json.loads(response.stdout)["data"]
        for i, name in enumerate(batch):
            repo = data[f"r{i}"]
            if not repo:
                raise ValueError(f"{name}: repository unavailable")
            rows.append(release_status(name, repo))
    if as_json:
        print(json.dumps(rows, indent=2))
        return
    print(f"{'Package':24} {'Release':10} {'Master CI':10} {'PR':6} {'PR CI':10} Status")
    for row in rows:
        number = f"#{row['pr']}" if row["pr"] else "-"
        print(f"{row['package']:24} {row['release'] or '-':10} {row['master_ci'] or '-':10} "
              f"{number:6} {row['pr_ci'] or '-':10} {row['status']}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("audit", help="verify the manifest and Cargo's local resolution")
    tests = commands.add_parser("test", help="test the named packages and their consumers")
    tests.add_argument("packages", nargs="+", metavar="PACKAGE")
    mode = tests.add_mutually_exclusive_group()
    mode.add_argument("--plan", action="store_true", help="print affected packages only")
    mode.add_argument("--check", action="store_true", help="compile all targets without running tests")
    report = commands.add_parser("releases", help="show GitHub releases and CI using gh")
    report.add_argument("packages", nargs="*", metavar="PACKAGE")
    report.add_argument("--json", action="store_true", help="include URLs and commit IDs")
    args = parser.parse_args()
    base = Path(os.environ.get("RSEMU_SPLIT") or ROOT / "crates").resolve()
    manifest = tomllib.loads((ROOT / "crates.toml").read_text(encoding="utf-8"))["crates"]
    known = [*manifest, "rsemu"]
    if args.command != "audit":
        selected = [n if n in known else f"rsemu-{n}" for n in args.packages]
        for name in selected:
            if name not in known:
                parser.error(f"unknown package {name}")
        if args.command == "releases":
            releases(selected or known, args.json)
            return
    graph = packages(base, manifest)
    if args.command == "audit":
        audit(graph, manifest, graph)
        return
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
