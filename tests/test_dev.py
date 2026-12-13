"""Offline checks for dev.py. Run with python3 -m unittest discover -s tests."""

import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import dev


def package(*normal, test=()):
    return dev.Package(Path.cwd(), "0.1.0", set(normal), set(test))


class DependencyTests(unittest.TestCase):
    def setUp(self):
        self.graph = {
            "core": package(),
            "cpu": package("core"),
            "board": package("cpu"),
            "peer": package(test=["cpu"]),
            "consumer": package("peer"),
            "tool": package(test=["peer"]),
        }

    def test_dev_edges_stop_at_the_tested_package(self):
        self.assertEqual(dev.affected(self.graph, ["core"]), ["core", "cpu", "board", "peer"])

    def test_changed_dev_consumer_propagates_its_own_changes(self):
        self.assertEqual(
            dev.affected(self.graph, ["peer", "cpu"]),
            ["cpu", "board", "peer", "consumer", "tool"],
        )

    def test_manifest_edges(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            siblings = ["rsemu-build", "rsemu-test", "rsemu-optional"]
            for name in [*siblings, "rsemu"]:
                (base / name).mkdir()
                cargo = base / name / "Cargo.toml"
                cargo.write_text(f'[package]\nname="{name}"\nversion="1.0.0"\n')
            with cargo.open("a") as out:
                out.write("""
[dependencies]
other = "1"
alias = { package = "rsemu-optional", version = "1", optional = true }
[target.'cfg(unix)'.build-dependencies]
rsemu-build = "1"
[target.'cfg(unix)'.dev-dependencies]
rsemu-test = "1"
""")
            graph = dev.packages(base, siblings)
            self.assertEqual(graph["rsemu"].normal, {"rsemu-build", "rsemu-optional"})
            self.assertEqual(graph["rsemu"].dev, {"rsemu-test"})

    @patch("dev.check_resolution", return_value=[])
    def test_manifest_matches_production_deps_in_order(self, _check):
        with self.assertRaisesRegex(ValueError, "update crates.toml"):
            dev.audit(self.graph, {"cpu": {"deps": []}}, ["cpu"])
        graph = dict(reversed(self.graph.items()))
        with self.assertRaisesRegex(ValueError, "must follow"):
            dev.audit(graph, {"cpu": {"deps": ["core"]}}, ["cpu"])

    @patch("dev.subprocess.run")
    def test_registry_duplicates_and_missing_siblings(self, run):
        local = dict(name="cpu", version="0.1.0", manifest_path="Cargo.toml", source=None)
        registry = dict(local, version="0.1.1", source="registry+index", manifest_path="cache/Cargo.toml")
        for entries, expected in [
            ([local], []), ([local, registry], ["from registry+index"]), ([], ["missing"]),
        ]:
            run.return_value = subprocess.CompletedProcess([], 0, json.dumps({"packages": entries}))
            errors = dev.check_resolution("peer", self.graph)
            self.assertEqual(len(errors), len(expected))
            for message in expected:
                self.assertIn(message, errors[0])


class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.commit = {
            "parents": {"nodes": [{"oid": "base"}]},
            "statusCheckRollup": {"state": "SUCCESS"},
        }
        self.pr = {
            "headRefName": "release-plz-branch", "number": 1, "headRefOid": "head",
            "baseRefOid": "base", "isCrossRepository": False, "isDraft": False,
            "title": "chore: release v1.0.0", "url": "https://example.org",
            "reviewDecision": None, "mergeStateStatus": "CLEAN",
            "commits": {"nodes": [{"commit": self.commit}]},
        }
        self.repo = {
            "defaultBranchRef": {"name": "master", "target": {
                "oid": "base", "statusCheckRollup": {"state": "SUCCESS"},
            }},
            "pullRequests": {"nodes": [self.pr], "pageInfo": {"hasNextPage": False}},
            "latestRelease": {"tagName": "v0.9.0"},
        }

    def status(self):
        return dev.release_status("example", self.repo)["status"]

    def test_successful_checks_require_review_of_a_current_diff(self):
        self.assertEqual(self.status(), "review diff")
        self.commit["parents"]["nodes"][0]["oid"] = "old"
        self.assertEqual(self.status(), "outdated")

    def test_incomplete_or_failed_checks(self):
        self.commit["statusCheckRollup"] = None
        self.assertEqual(self.status(), "awaiting CI")
        self.repo["defaultBranchRef"]["target"]["statusCheckRollup"]["state"] = "FAILURE"
        self.assertEqual(self.status(), "CI failed")

    def test_ignore_forks_and_detect_ambiguous_results(self):
        self.pr["isCrossRepository"] = True
        self.assertEqual(self.status(), "no release PR")
        self.pr["isCrossRepository"] = False
        self.repo["pullRequests"]["nodes"].append(dict(self.pr, number=2))
        self.assertEqual(self.status(), "inspect PR list")

    def test_draft_and_requested_changes(self):
        self.pr["isDraft"] = True
        self.assertEqual(self.status(), "draft")
        self.pr.update(isDraft=False, reviewDecision="CHANGES_REQUESTED")
        self.assertEqual(self.status(), "changes requested")
