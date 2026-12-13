"""Run each family's README example against published crates or local checkouts."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib


ROOT = Path(__file__).resolve().parents[1]
CRATES = Path(os.environ.get("RSEMU_SPLIT") or ROOT / "crates")


def example(readme, language):
    match = re.search(r"^```" + language + r"\n(.*?)^```$", readme, re.M | re.S)
    if not match:
        raise ValueError(f"missing {language} example")
    return match[1]


def check(name, root, local):
    repo = CRATES / name
    readme = (repo / "README.md").read_text(encoding="utf-8")
    project = root / name
    (project / "src").mkdir(parents=True)
    manifest = f'[package]\nname = "example-{name}"\nversion = "0.0.0"\nedition = "2024"\n\n'
    manifest += example(readme, "toml")
    (project / "Cargo.toml").write_text(manifest, encoding="utf-8")
    (project / "src/main.rs").write_text(example(readme, "rust"), encoding="utf-8")

    # Keep feature resolution independent and share only the build artifacts.
    subprocess.run(["cargo", "run", "--quiet"], cwd=project, check=True)
    metadata = subprocess.check_output(
        ["cargo", "metadata", "--locked", "--format-version", "1", "--quiet"],
        cwd=project, text=True,
    )
    packages = json.loads(metadata)["packages"]
    current = tomllib.loads((repo / "Cargo.toml").read_text())["package"]["version"]
    series = current.rsplit(".", 1)[0]
    versions = [p["version"] for p in packages if p["name"] == name]
    if not any(v.startswith(series + ".") for v in versions):
        raise ValueError(f"example did not resolve {name} {series}.x")
    for package in packages:
        if not package["name"].startswith("rsemu-"):
            continue
        if local:
            expected = (CRATES / package["name"] / "Cargo.toml").resolve()
            if Path(package["manifest_path"]).resolve() != expected:
                raise ValueError(f"{package['name']} did not come from {expected}")
        elif not (package["source"] or "").startswith("registry+"):
            raise ValueError(f"{package['name']} did not come from the registry")


def main():
    names = tomllib.loads((ROOT / "crates.toml").read_text())["crates"]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--local", action="store_true", help="require local family checkouts")
    parser.add_argument("crates", nargs="*", help="full package names (default: all)")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="rsemu-readmes-") as tmp:
        if args.local:
            config = Path(tmp) / ".cargo" / "config.toml"
            config.parent.mkdir()
            with config.open("w", encoding="utf-8") as out:
                subprocess.run(
                    [sys.executable, ROOT / "gen-patch.py", "--path", CRATES.resolve()],
                    stdout=out, check=True,
                )
        target = os.environ.get("CARGO_TARGET_DIR") or Path(tmp) / "target"
        os.environ["CARGO_TARGET_DIR"] = str(Path(target).resolve())
        for name in args.crates or names:
            if name not in names:
                parser.error(f"unknown family crate {name}")
            print(f"Checking {name}", flush=True)
            check(name, Path(tmp), args.local)


if __name__ == "__main__":
    main()
