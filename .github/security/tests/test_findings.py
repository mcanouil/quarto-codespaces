"""Tests for the script that merges and classifies Trivy findings."""

import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

SECURITY_DIR = Path(__file__).resolve().parent.parent
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(SECURITY_DIR))

import findings

TODAY = date(2026, 12, 17)
TAGS = ("release-amd64", "release-arm64")


def load_fixture(tag: str) -> dict:
    """Read the Trivy JSON fixture of one tag."""
    return json.loads((FIXTURES / f"{tag}.json").read_text(encoding="utf-8"))


def julia_vuln(target: str) -> dict:
    """Build a Julia finding as merge() sees it, with the result target attached."""
    return {
        "VulnerabilityID": "CVE-2025-59375",
        "PkgName": "Expat_jll",
        "PkgPath": None,
        "PkgIdentifier": {"PURL": "pkg:julia/Expat_jll@2.6.5%2B0?uuid=2e61"},
        "InstalledVersion": "2.6.5+0",
        "FixedVersion": "2.7.3+0",
        "Status": "fixed",
        "Severity": "HIGH",
        "Target": target,
    }


def go_vuln() -> dict:
    """Build a finding of the Go standard library, with no package path."""
    return {
        "VulnerabilityID": "CVE-2025-68121",
        "PkgName": "stdlib",
        "PkgPath": None,
        "PkgIdentifier": {"PURL": "pkg:golang/stdlib@v1.23.8"},
        "InstalledVersion": "v1.23.8",
        "FixedVersion": "1.24.13, 1.25.7",
        "Status": "fixed",
        "Severity": "CRITICAL",
    }


def rule(glob: str, expires: str = "2027-12-17") -> dict:
    """Build one upstream-only rule."""
    return {
        "id": "test-rule",
        "glob": glob,
        "statement": "Upstream documentation manifest, not runtime code.",
        "expires": expires,
    }


class CliRun:
    """Run main() in a temporary output folder and keep its outputs."""

    def __init__(
        self,
        inputs: dict[str, dict],
        expected: tuple[str, ...] = TAGS,
        rules: list[dict] | None = None,
        previous: dict | None = None,
    ) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = Path(self._tmp.name)
        args = []
        for tag, data in inputs.items():
            path = tmp / f"in-{tag}.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            args += ["--input", f"{tag}={path}"]
        rules_path = tmp / "rules.json"
        rules_path.write_text(
            json.dumps({"rules": rules if rules is not None else load_rules_file()}),
            encoding="utf-8",
        )
        args += ["--expected", ",".join(expected), "--rules", str(rules_path)]
        if previous is not None:
            previous_path = tmp / "previous.json"
            previous_path.write_text(json.dumps(previous), encoding="utf-8")
            args += ["--previous", str(previous_path)]
        self.out = tmp / "out"
        args += ["--out-dir", str(self.out), "--today", TODAY.isoformat()]
        self.stderr = io.StringIO()
        with contextlib.redirect_stderr(self.stderr):
            self.code = findings.main(args)

    def read(self, name: str) -> str:
        """Return the text of one output file."""
        return (self.out / name).read_text(encoding="utf-8")

    def json(self, name: str) -> dict:
        """Return one JSON output file."""
        return json.loads(self.read(name))

    def close(self) -> None:
        """Remove the temporary folder."""
        self._tmp.cleanup()


def load_rules_file() -> list[dict]:
    """Read the committed upstream-only rules."""
    path = SECURITY_DIR / "upstream-only.json"
    return json.loads(path.read_text(encoding="utf-8"))["rules"]


class KeyTests(unittest.TestCase):
    """The key must stay stable across Julia version bumps."""

    def test_key_ignores_version_segments(self) -> None:
        old = julia_vuln(
            "home/vscode/.julia/juliaup/julia-1.13.5+0.aarch64.linux.gnu/"
            "share/julia/stdlib/v1.13/TOML/docs/Manifest.toml"
        )
        new = julia_vuln(
            "home/vscode/.julia/juliaup/julia-1.14.0+0.x64.linux.gnu/"
            "share/julia/stdlib/v1.14/TOML/docs/Manifest.toml"
        )
        self.assertEqual(findings.finding_key(old), findings.finding_key(new))
        old_pkg = julia_vuln(
            "home/vscode/.julia/packages/PrecompileTools/nfDyG/docs/Manifest.toml"
        )
        new_pkg = julia_vuln(
            "home/vscode/.julia/packages/PrecompileTools/Xy12Z/docs/Manifest.toml"
        )
        self.assertEqual(findings.finding_key(old_pkg), findings.finding_key(new_pkg))
        self.assertNotEqual(findings.finding_key(old), findings.finding_key(old_pkg))

    def test_key_ignores_julia_environment_version(self) -> None:
        old = julia_vuln("home/vscode/.julia/environments/v1.13/Manifest.toml")
        new = julia_vuln("home/vscode/.julia/environments/v1.14/Manifest.toml")
        self.assertEqual(findings.finding_key(old), findings.finding_key(new))

    def test_key_keeps_installed_version(self) -> None:
        vuln = julia_vuln("home/vscode/.julia/packages/A/abcde/docs/Manifest.toml")
        bumped = dict(vuln, InstalledVersion="2.7.3+0")
        self.assertNotEqual(findings.finding_key(vuln), findings.finding_key(bumped))


class MergeTests(unittest.TestCase):
    """Findings from several tags merge into one result per key."""

    def test_same_finding_in_two_tags_merges(self) -> None:
        forward = CliRun({tag: load_fixture(tag) for tag in TAGS})
        backward = CliRun({tag: load_fixture(tag) for tag in reversed(TAGS)})
        try:
            self.assertEqual(forward.code, 0, forward.stderr.getvalue())
            results = forward.json("trivy.sarif")["runs"][0]["results"]
            brace = [r for r in results if r["ruleId"] == "CVE-2026-102276"]
            self.assertEqual(len(brace), 1)
            self.assertIn("release-amd64, release-arm64", brace[0]["message"]["text"])
            self.assertEqual(
                forward.read("trivy.sarif"),
                backward.read("trivy.sarif"),
            )
        finally:
            forward.close()
            backward.close()

    def test_merge_keeps_tags_per_key(self) -> None:
        merged = findings.merge({tag: load_fixture(tag) for tag in TAGS})
        keys = [finding.key for finding in merged]
        self.assertEqual(len(keys), len(set(keys)))
        for finding in merged:
            self.assertEqual(finding.tags, set(TAGS))


class ClassTests(unittest.TestCase):
    """Each finding lands in the right class and the right output."""

    def test_unfixed_goes_to_issue_not_sarif(self) -> None:
        run = CliRun({tag: load_fixture(tag) for tag in TAGS})
        try:
            self.assertEqual(run.code, 0, run.stderr.getvalue())
            rule_ids = {
                r["ruleId"] for r in run.json("trivy.sarif")["runs"][0]["results"]
            }
            self.assertNotIn("CVE-2026-0001", rule_ids)
            self.assertIn("CVE-2026-0001", run.read("issue.md"))
            classes = {
                f["cve"]: f["class"] for f in run.json("inventory.json")["findings"]
            }
            self.assertEqual(classes["CVE-2026-0001"], "unfixed")
        finally:
            run.close()

    def test_sarif_holds_only_fixable_critical_and_high(self) -> None:
        run = CliRun({tag: load_fixture(tag) for tag in TAGS})
        try:
            rule_ids = sorted(
                r["ruleId"] for r in run.json("trivy.sarif")["runs"][0]["results"]
            )
            self.assertEqual(rule_ids, ["CVE-2025-47273", "CVE-2026-102276"])
        finally:
            run.close()

    def test_upstream_only_rule_filters_with_statement(self) -> None:
        run = CliRun({tag: load_fixture(tag) for tag in TAGS})
        try:
            inventory = run.json("inventory.json")["findings"]
            julia = [f for f in inventory if f["purl"].startswith("pkg:julia/")]
            self.assertEqual(len(julia), 2)
            for finding in julia:
                self.assertEqual(finding["class"], "upstream-only")
                self.assertTrue(finding["statement"])
            summary = run.read("summary.md")
            self.assertIn("CVE-2026-86413", summary)
            self.assertIn(julia[0]["statement"], summary)
        finally:
            run.close()

    def test_expired_rule_is_reported_and_ignored(self) -> None:
        vuln = julia_vuln("home/vscode/.julia/packages/A/abcde/docs/Manifest.toml")
        expired = rule("*/.julia/packages/*/docs/*", expires="2026-01-01")
        self.assertEqual(findings.classify(vuln, [expired], TODAY), "fixable")
        run = CliRun({tag: load_fixture(tag) for tag in TAGS}, rules=[expired])
        try:
            self.assertEqual(run.code, 0, run.stderr.getvalue())
            self.assertIn("test-rule", run.read("summary.md"))
            self.assertIn("expired", run.stderr.getvalue())
            rule_ids = {
                r["ruleId"] for r in run.json("trivy.sarif")["runs"][0]["results"]
            }
            self.assertIn("CVE-2025-59375", rule_ids)
            self.assertEqual(
                run.json("inventory.json")["expired_rules"][0]["id"], "test-rule"
            )
        finally:
            run.close()

    def test_rule_outside_allowed_folders_is_rejected(self) -> None:
        with self.assertRaises(findings.InputError):
            findings.validate_rules([rule("*/usr/lib/*")])

    def test_shipped_rules_are_valid(self) -> None:
        rules = json.loads((SECURITY_DIR / "upstream-only.json").read_text("utf-8"))
        findings.validate_rules(rules["rules"])

    def test_go_binary_finding_matches_esbuild_rule(self) -> None:
        shipped = json.loads((SECURITY_DIR / "upstream-only.json").read_text("utf-8"))
        report = {
            "Results": [
                {
                    "Type": "gobinary",
                    "Target": "opt/quarto/bin/tools/x86_64/esbuild",
                    "Vulnerabilities": [go_vuln()],
                },
                {
                    "Type": "gobinary",
                    "Target": "usr/bin/gh",
                    "Vulnerabilities": [go_vuln()],
                },
            ]
        }
        esbuild, gh = findings.iter_vulns(report, "Vulnerabilities")
        self.assertEqual(
            findings.classify(esbuild, shipped["rules"], TODAY), "upstream-only"
        )
        self.assertEqual(findings.classify(gh, shipped["rules"], TODAY), "fixable")

    def test_npm_tar_finding_matches_tar_rule(self) -> None:
        shipped = json.loads((SECURITY_DIR / "upstream-only.json").read_text("utf-8"))
        tar = dict(
            go_vuln(),
            PkgPath="usr/lib/node_modules/npm/node_modules/tar/package.json",
        )
        other = dict(
            go_vuln(),
            PkgPath="usr/lib/node_modules/npm/node_modules/semver/package.json",
        )
        self.assertEqual(
            findings.classify(tar, shipped["rules"], TODAY), "upstream-only"
        )
        self.assertEqual(findings.classify(other, shipped["rules"], TODAY), "fixable")

    def test_trivyignore_suppressed_not_in_sarif(self) -> None:
        run = CliRun({tag: load_fixture(tag) for tag in TAGS})
        try:
            sarif = run.read("trivy.sarif")
            self.assertNotIn("CVE-2026-102278", sarif)
            inventory = run.json("inventory.json")
            cves = {f["cve"] for f in inventory["findings"]}
            self.assertNotIn("CVE-2026-102278", cves)
            self.assertEqual(inventory["suppressed"][0]["cve"], "CVE-2026-102278")
            self.assertIn("CVE-2026-102278", run.read("summary.md"))
        finally:
            run.close()


class PreviousRunTests(unittest.TestCase):
    """New findings come from the inventory of the previous run."""

    def test_no_previous_inventory(self) -> None:
        run = CliRun({tag: load_fixture(tag) for tag in TAGS})
        try:
            self.assertEqual(run.code, 0, run.stderr.getvalue())
            self.assertEqual(run.read("new-critical.txt"), "")
            self.assertIn("No previous inventory", run.read("summary.md"))
        finally:
            run.close()

    def test_new_critical_listed(self) -> None:
        previous = {"generated": "2026-12-16T00:00:00+00:00", "findings": []}
        run = CliRun({tag: load_fixture(tag) for tag in TAGS}, previous=previous)
        try:
            self.assertEqual(run.code, 0, run.stderr.getvalue())
            self.assertEqual(run.read("new-critical.txt"), "CVE-2026-0001\n")
        finally:
            run.close()

    def test_known_critical_not_listed_again(self) -> None:
        first = CliRun({tag: load_fixture(tag) for tag in TAGS})
        try:
            previous = first.json("inventory.json")
        finally:
            first.close()
        run = CliRun({tag: load_fixture(tag) for tag in TAGS}, previous=previous)
        try:
            self.assertEqual(run.read("new-critical.txt"), "")
        finally:
            run.close()


class FailureTests(unittest.TestCase):
    """Partial or oversized input stops the run before upload."""

    def test_missing_tag_fails(self) -> None:
        run = CliRun({"release-amd64": load_fixture("release-amd64")})
        try:
            self.assertEqual(run.code, 2)
            self.assertIn("release-arm64", run.stderr.getvalue())
            self.assertFalse((run.out / "trivy.sarif").exists())
        finally:
            run.close()

    def test_too_many_results_fails(self) -> None:
        data = load_fixture("release-amd64")
        template = data["Results"][2]["Vulnerabilities"][0]
        data["Results"][2]["Vulnerabilities"] = [
            dict(template, InstalledVersion=f"1.{index}")
            for index in range(findings.MAX_SARIF_RESULTS + 1)
        ]
        run = CliRun({"release-amd64": data}, expected=("release-amd64",))
        try:
            self.assertEqual(run.code, 2)
            self.assertFalse((run.out / "trivy.sarif").exists())
        finally:
            run.close()


class OutputTests(unittest.TestCase):
    """The SARIF and the issue body keep within GitHub limits."""

    def test_sarif_has_security_severity(self) -> None:
        run = CliRun({tag: load_fixture(tag) for tag in TAGS})
        try:
            sarif = run.json("trivy.sarif")
            rules = sarif["runs"][0]["tool"]["driver"]["rules"]
            self.assertTrue(rules)
            for sarif_rule in rules:
                score = float(sarif_rule["properties"]["security-severity"])
                self.assertGreaterEqual(score, 7.0)
            for result in sarif["runs"][0]["results"]:
                fingerprint = result["partialFingerprints"]["primaryLocationLineHash"]
                self.assertNotIn("release", fingerprint)
                uri = result["locations"][0]["physicalLocation"]["artifactLocation"][
                    "uri"
                ]
                self.assertTrue(uri)
        finally:
            run.close()

    def test_issue_body_truncated(self) -> None:
        data = load_fixture("release-amd64")
        template = data["Results"][0]["Vulnerabilities"][0]
        data["Results"][0]["Vulnerabilities"] = [
            dict(template, VulnerabilityID=f"CVE-2026-{index:05d}")
            for index in range(3000)
        ]
        run = CliRun({"release-amd64": data}, expected=("release-amd64",))
        try:
            self.assertEqual(run.code, 0, run.stderr.getvalue())
            body = run.read("issue.md")
            self.assertLess(len(body), findings.MAX_ISSUE_BODY)
            self.assertIn("inventory", body.splitlines()[-1])
        finally:
            run.close()


if __name__ == "__main__":
    unittest.main()
