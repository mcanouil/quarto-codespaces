"""Merge Trivy JSON reports of several image tags and classify their findings.

Each finding gets one class:

- ``fixable``: a fix version exists and this repository controls the version.
  CRITICAL and HIGH fixable findings go to the SARIF file for the Security tab.
- ``upstream-only``: a fix version exists, but the path matches an active rule
  of the upstream-only rules file.
- ``unfixed``: no fix version exists.
  CRITICAL and HIGH unfixed findings go to the pinned issue body.

All findings go to the inventory and the run summary.

Usage:
    python3 findings.py --input <tag>=<trivy.json> [--input ...]
        --expected <tag>[,<tag>...] --rules upstream-only.json
        [--previous <inventory.json>] --out-dir <dir> [--today YYYY-MM-DD]

Exit codes: 0 on success, 1 on unreadable or invalid input,
2 when an expected tag has no input or the SARIF would hold too many results.
"""

import argparse
import hashlib
import json
import os
import re
import sys
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from fnmatch import fnmatchcase
from pathlib import Path

SARIF_SEVERITIES = ("CRITICAL", "HIGH")
SEVERITY_ORDER = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "UNKNOWN")
CLASSES = ("fixable", "upstream-only", "unfixed")
# GitHub code scanning reads properties.security-severity as a CVSS-like score:
# 9.0 and above shows as critical, 7.0 to 8.9 as high.
SECURITY_SEVERITY = {"CRITICAL": "9.5", "HIGH": "8.0"}
MAX_SARIF_RESULTS = 5000
MAX_ISSUE_BODY = 65536
ISSUE_BODY_MARGIN = 1024
ALLOWED_RULE_GLOB = re.compile(
    r"\.julia/(juliaup|packages)/.*/(docs|test|benchmark)/"
    r"|^opt/quarto/bin/tools/\*/esbuild$"
    r"|^usr/lib/node_modules/npm/node_modules/tar/package\.json$"
)
PATH_NORMALISATION = (
    (re.compile(r"julia-\d+(\.\d+)*\+\d+\.[a-z0-9_]+\.linux\.gnu"), "julia-VERSION"),
    (re.compile(r"(\.julia/packages/[^/]+)/[^/]+/"), r"\1/SLUG/"),
    (re.compile(r"(stdlib/)v\d+\.\d+/"), r"\1vMAJOR.MINOR/"),
    (re.compile(r"(\.julia/environments/)v\d+\.\d+/"), r"\1vMAJOR.MINOR/"),
)

EXIT_INPUT_ERROR = 1
EXIT_UNSAFE_UPLOAD = 2


class InputError(Exception):
    """An input file or argument cannot be used."""


@dataclass
class Finding:
    """One vulnerability, merged across every tag where it appears."""

    key: str
    vuln: dict
    path: str
    tags: set[str] = field(default_factory=set)
    cls: str = ""
    rule: dict | None = None

    @property
    def cve(self) -> str:
        """The vulnerability identifier."""
        return self.vuln.get("VulnerabilityID") or ""

    @property
    def purl(self) -> str:
        """The package URL, or the package name when Trivy gives no URL."""
        return package_url(self.vuln)

    @property
    def package(self) -> str:
        """The package name."""
        return self.vuln.get("PkgName") or ""

    @property
    def version(self) -> str:
        """The installed version."""
        return self.vuln.get("InstalledVersion") or ""

    @property
    def fixed(self) -> str:
        """The fix versions, empty when none exists."""
        return self.vuln.get("FixedVersion") or ""

    @property
    def severity(self) -> str:
        """The Trivy severity, in upper case."""
        return (self.vuln.get("Severity") or "UNKNOWN").upper()

    @property
    def fingerprint(self) -> str:
        """A stable hash of the key, never of the tags."""
        return hashlib.sha256(self.key.encode("utf-8")).hexdigest()

    def sorted_tags(self) -> list[str]:
        """The affected tags, in a stable order."""
        return sorted(self.tags)


def package_url(vuln: dict) -> str:
    """Return the package URL of a Trivy finding, or its package name."""
    identifier = vuln.get("PkgIdentifier") or {}
    return identifier.get("PURL") or vuln.get("PkgName") or ""


def normalise_path(path: str) -> str:
    """Remove the Julia version, architecture and package slug from a path.

    Args:
        path: A path from a Trivy finding.

    Returns:
        The path with the segments that change on a version bump replaced by
        fixed placeholders.
    """
    for pattern, replacement in PATH_NORMALISATION:
        path = pattern.sub(replacement, path)
    return path


def finding_path(vuln: dict) -> str:
    """Return the normalised path of a finding.

    Args:
        vuln: A Trivy finding. For Julia and Go binary results, merge() copies the
            result ``Target`` (the manifest or binary path) into the finding.

    Returns:
        The normalised ``PkgPath``, else the normalised ``Target``, else an
        empty string.
    """
    path = vuln.get("PkgPath") or vuln.get("Target") or ""
    return normalise_path(path)


def finding_key(vuln: dict) -> str:
    """Return the key that identifies a finding across tags and runs.

    Args:
        vuln: A Trivy finding, with ``Target`` set for Julia results.

    Returns:
        The vulnerability identifier, package URL, installed version and
        normalised path, joined by ``|``.
    """
    return "|".join(
        (
            vuln.get("VulnerabilityID") or "",
            package_url(vuln),
            vuln.get("InstalledVersion") or "",
            finding_path(vuln),
        )
    )


def rule_expired(rule: dict, today: date) -> bool:
    """Return whether an upstream-only rule is past its ``expires`` date."""
    return date.fromisoformat(rule["expires"]) < today


def validate_rules(rules: list[dict]) -> list[dict]:
    """Check the upstream-only rules.

    Each rule needs ``id``, ``glob``, ``statement`` and ``expires`` (ISO date).
    The glob uses ``fnmatch`` syntax, where ``*`` also matches ``/``.
    It must point at a ``docs``, ``test`` or ``benchmark`` folder under
    ``.julia/juliaup`` or ``.julia/packages``, at the esbuild binary that
    Quarto bundles, or at the ``tar`` package that npm bundles.

    Args:
        rules: The rules, as read from the rules file.

    Returns:
        The same rules.

    Raises:
        InputError: A rule is incomplete or its glob is outside the allowed
            folders.
    """
    for index, rule in enumerate(rules):
        missing = [k for k in ("id", "glob", "statement", "expires") if not rule.get(k)]
        if missing:
            raise InputError(f"Rule {index} misses {', '.join(missing)}.")
        try:
            date.fromisoformat(rule["expires"])
        except ValueError as error:
            raise InputError(
                f"Rule {rule['id']}: expires {rule['expires']!r} is not an ISO date."
            ) from error
        if not ALLOWED_RULE_GLOB.search(rule["glob"]):
            raise InputError(
                f"Rule {rule['id']}: glob {rule['glob']!r} must point at a docs, "
                "test or benchmark folder under .julia/juliaup or .julia/packages, "
                "at the esbuild binary of Quarto, or at the tar package of npm."
            )
    return rules


def matching_rule(vuln: dict, rules: list[dict], today: date) -> dict | None:
    """Return the first active upstream-only rule that matches a finding."""
    path = finding_path(vuln)
    if not path:
        return None
    for rule in rules:
        if not rule_expired(rule, today) and fnmatchcase(path, rule["glob"]):
            return rule
    return None


def classify(vuln: dict, rules: list[dict], today: date) -> str:
    """Return the class of a finding.

    Args:
        vuln: A Trivy finding, with ``Target`` set for Julia results.
        rules: The upstream-only rules. Expired rules are ignored.
        today: The date that decides whether a rule has expired.

    Returns:
        ``"unfixed"`` when no fix version exists, ``"upstream-only"`` when an
        active rule matches the path, else ``"fixable"``.
    """
    if not vuln.get("FixedVersion"):
        return "unfixed"
    if matching_rule(vuln, rules, today) is not None:
        return "upstream-only"
    return "fixable"


def iter_vulns(report: dict, entry: str) -> Iterable[dict]:
    """Yield the findings of one Trivy report.

    Args:
        report: A Trivy JSON report.
        entry: ``"Vulnerabilities"`` for findings, or
            ``"ExperimentalModifiedFindings"`` for suppressed findings.

    Yields:
        Each finding, with ``Target`` set for Julia and Go binary results. Suppressed
        findings also carry ``SuppressionStatement`` and ``SuppressionSource``.
    """
    for result in report.get("Results") or []:
        has_target_path = result.get("Type") in ("julia", "gobinary")
        for item in result.get(entry) or []:
            if entry == "ExperimentalModifiedFindings":
                if item.get("Type") != "vulnerability":
                    continue
                vuln = dict(
                    item.get("Finding") or {},
                    SuppressionStatement=item.get("Statement") or "",
                    SuppressionSource=item.get("Source") or "",
                )
            else:
                vuln = dict(item)
            if has_target_path:
                vuln["Target"] = result.get("Target") or ""
            yield vuln


def merge_entries(inputs: dict[str, dict], entry: str) -> list[Finding]:
    """Merge one kind of entry of every report into one finding per key."""
    merged: dict[str, Finding] = {}
    for tag, report in inputs.items():
        for vuln in iter_vulns(report, entry):
            key = finding_key(vuln)
            if key not in merged:
                merged[key] = Finding(key=key, vuln=vuln, path=finding_path(vuln))
            merged[key].tags.add(tag)
    return sorted(merged.values(), key=lambda finding: finding.key)


def merge(inputs: dict[str, dict]) -> list[Finding]:
    """Merge the findings of several tags.

    Args:
        inputs: The Trivy JSON report of each tag.

    Returns:
        One finding per key, sorted by key, each with the set of tags where it
        appears. The findings are not classified yet.
    """
    return merge_entries(inputs, "Vulnerabilities")


def merge_suppressed(inputs: dict[str, dict]) -> list[Finding]:
    """Merge the findings that Trivy suppressed (``.github/security/trivyignore.yaml``)."""
    return merge_entries(inputs, "ExperimentalModifiedFindings")


def severity_rank(severity: str) -> int:
    """Return the sort rank of a severity, CRITICAL first."""
    if severity in SEVERITY_ORDER:
        return SEVERITY_ORDER.index(severity)
    return len(SEVERITY_ORDER)


def location_uri(finding: Finding) -> str:
    """Return a stable, synthetic SARIF location for a finding."""
    if finding.path:
        return finding.path
    purl = finding.purl.removeprefix("pkg:").split("?", 1)[0]
    return f"packages/{purl}"


def build_sarif(findings: list[Finding]) -> dict:
    """Build the SARIF log of the fixable CRITICAL and HIGH findings.

    Args:
        findings: The classified findings.

    Returns:
        A SARIF 2.1.0 log with one result per key and one rule per CVE.
        Each result carries a ``primaryLocationLineHash`` derived from the
        key only.
    """
    selected = [
        f for f in findings if f.cls == "fixable" and f.severity in SARIF_SEVERITIES
    ]
    rules: dict[str, dict] = {}
    for finding in by_severity(selected):
        rules.setdefault(finding.cve, sarif_rule(finding))
    results = []
    for finding in selected:
        level = sarif_level(finding.severity)
        message = (
            f"Package: {finding.package}\n"
            f"Installed version: {finding.version}\n"
            f"Fixed version: {finding.fixed}\n"
            f"Severity: {finding.severity}\n"
            f"Path: {finding.path or 'none'}\n"
            f"Tags: {', '.join(finding.sorted_tags())}"
        )
        results.append(
            {
                "ruleId": finding.cve,
                "level": level,
                "message": {"text": message},
                "locations": [
                    {
                        "physicalLocation": {
                            "artifactLocation": {"uri": location_uri(finding)},
                            "region": {"startLine": 1},
                        }
                    }
                ],
                "partialFingerprints": {"primaryLocationLineHash": finding.fingerprint},
            }
        )
    return {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "Trivy",
                        "informationUri": "https://github.com/aquasecurity/trivy",
                        "rules": [rules[cve] for cve in sorted(rules)],
                    }
                },
                "results": results,
            }
        ],
    }


def sarif_level(severity: str) -> str:
    """Return the SARIF level of a severity: ``error`` for CRITICAL, else ``warning``."""
    return "error" if severity == "CRITICAL" else "warning"


def sarif_rule(finding: Finding) -> dict:
    """Build the SARIF rule of one CVE."""
    title = finding.vuln.get("Title") or finding.cve
    rule = {
        "id": finding.cve,
        "name": finding.cve,
        "shortDescription": {"text": title},
        "fullDescription": {"text": finding.vuln.get("Description") or title},
        "defaultConfiguration": {"level": sarif_level(finding.severity)},
        "properties": {
            "security-severity": SECURITY_SEVERITY[finding.severity],
            "tags": ["security", finding.severity],
        },
    }
    primary_url = finding.vuln.get("PrimaryURL")
    if primary_url:
        rule["helpUri"] = primary_url
    return rule


def inventory_entry(finding: Finding) -> dict:
    """Return the inventory record of one finding."""
    return {
        "key": finding.key,
        "cve": finding.cve,
        "purl": finding.purl,
        "package": finding.package,
        "version": finding.version,
        "fixed": finding.fixed,
        "severity": finding.severity,
        "status": finding.vuln.get("Status") or "",
        "class": finding.cls,
        "path": finding.path,
        "tags": finding.sorted_tags(),
        "rule": finding.rule["id"] if finding.rule else None,
        "statement": finding.rule["statement"] if finding.rule else None,
        "title": finding.vuln.get("Title") or "",
    }


def suppressed_entry(finding: Finding) -> dict:
    """Return the inventory record of one suppressed finding."""
    return {
        "key": finding.key,
        "cve": finding.cve,
        "purl": finding.purl,
        "package": finding.package,
        "version": finding.version,
        "severity": finding.severity,
        "path": finding.path,
        "tags": finding.sorted_tags(),
        "source": finding.vuln.get("SuppressionSource") or "",
        "statement": finding.vuln.get("SuppressionStatement") or "",
    }


def build_inventory(
    findings: list[Finding],
    suppressed: list[Finding],
    expired: list[dict],
    generated: datetime,
) -> dict:
    """Build the inventory of every finding of the run."""
    return {
        "generated": generated.isoformat(),
        "findings": [inventory_entry(f) for f in findings],
        "suppressed": [suppressed_entry(f) for f in suppressed],
        "expired_rules": expired,
    }


def new_keys(findings: list[Finding], previous: dict | None) -> set[str] | None:
    """Return the keys absent from the previous inventory, or None without one."""
    if previous is None:
        return None
    known = {entry.get("key") for entry in previous.get("findings") or []}
    return {f.key for f in findings if f.key not in known}


def new_critical(findings: list[Finding], new: set[str] | None) -> list[str]:
    """Return the CVEs of new unfixed CRITICAL findings, sorted and unique."""
    if not new:
        return []
    return sorted(
        {
            f.cve
            for f in findings
            if f.key in new and f.cls == "unfixed" and f.severity == "CRITICAL"
        }
    )


def cell(value: str) -> str:
    """Escape a value for a Markdown table cell."""
    return value.replace("|", "\\|").replace("\n", " ")


def table(header: list[str], rows: list[list[str]]) -> list[str]:
    """Return the lines of a Markdown table."""
    lines = ["| " + " | ".join(header) + " |", "|" + " --- |" * len(header)]
    lines += ["| " + " | ".join(cell(value) for value in row) + " |" for row in rows]
    return lines


def by_severity(findings: Iterable[Finding]) -> list[Finding]:
    """Sort findings by severity, then CVE, then key."""
    return sorted(findings, key=lambda f: (severity_rank(f.severity), f.cve, f.key))


def build_summary(
    tags: list[str],
    findings: list[Finding],
    suppressed: list[Finding],
    expired: list[dict],
    new: set[str] | None,
) -> str:
    """Build the Markdown job summary of the run."""
    lines = ["# Vulnerability scan", "", f"Tags: {', '.join(tags)}.", ""]

    lines += ["## Findings per class and severity", ""]
    rows = []
    for cls in CLASSES:
        counts = [
            sum(1 for f in findings if f.cls == cls and f.severity == severity)
            for severity in SEVERITY_ORDER
        ]
        rows.append([cls, *(str(count) for count in counts)])
    lines += table(["Class", *SEVERITY_ORDER], rows)
    lines.append("")

    lines += ["## New since the previous run", ""]
    if new is None:
        lines.append("No previous inventory: new findings are not computed.")
    elif not new:
        lines.append("No new finding.")
    else:
        lines += finding_table(by_severity(f for f in findings if f.key in new))
    lines.append("")

    if expired:
        lines += ["## Expired upstream-only rules", ""]
        lines.append("These rules no longer filter findings. Renew or remove them.")
        lines.append("")
        lines += table(
            ["Rule", "Glob", "Expired on"],
            [[r["id"], f"`{r['glob']}`", r["expires"]] for r in expired],
        )
        lines.append("")

    upstream = [f for f in findings if f.cls == "upstream-only"]
    if upstream:
        lines += ["## Upstream-only findings", ""]
        used = {f.rule["id"]: f.rule for f in upstream if f.rule}
        lines += table(
            ["Rule", "Statement"],
            [[rule_id, used[rule_id]["statement"]] for rule_id in sorted(used)],
        )
        lines.append("")
        lines += table(
            ["CVE", "Severity", "Package", "Version", "Rule", "Path"],
            [
                [
                    f.cve,
                    f.severity,
                    f.package,
                    f.version,
                    f.rule["id"] if f.rule else "",
                    f.path,
                ]
                for f in by_severity(upstream)
            ],
        )
        lines.append("")

    if suppressed:
        lines += ["## Suppressed by Trivy", ""]
        lines += table(
            ["CVE", "Severity", "Package", "Version", "Source", "Statement", "Tags"],
            [
                [
                    f.cve,
                    f.severity,
                    f.package,
                    f.version,
                    f.vuln.get("SuppressionSource") or "",
                    f.vuln.get("SuppressionStatement") or "",
                    ", ".join(f.sorted_tags()),
                ]
                for f in by_severity(suppressed)
            ],
        )
        lines.append("")

    return "\n".join(lines)


def finding_table(findings: list[Finding]) -> list[str]:
    """Return a Markdown table of findings with their class and tags."""
    return table(
        ["CVE", "Severity", "Class", "Package", "Version", "Tags"],
        [
            [
                f.cve,
                f.severity,
                f.cls,
                f.package,
                f.version,
                ", ".join(f.sorted_tags()),
            ]
            for f in findings
        ],
    )


def run_url() -> str:
    """Return the URL of the current GitHub Actions run, or an empty string."""
    server = os.environ.get("GITHUB_SERVER_URL")
    repository = os.environ.get("GITHUB_REPOSITORY")
    run_id = os.environ.get("GITHUB_RUN_ID")
    if server and repository and run_id:
        return f"{server}/{repository}/actions/runs/{run_id}"
    return ""


def build_issue(findings: list[Finding], url: str) -> str:
    """Build the pinned issue body: unfixed CRITICAL and HIGH findings.

    Args:
        findings: The classified findings.
        url: The URL of the run, or an empty string outside GitHub Actions.

    Returns:
        The Markdown body, shorter than ``MAX_ISSUE_BODY`` characters.
        When the table does not fit, the last line points at the inventory.
    """
    selected = by_severity(
        f for f in findings if f.cls == "unfixed" and f.severity in SARIF_SEVERITIES
    )
    run_text = f"[this run]({url})" if url else "this run"
    head = [
        "Unfixed CRITICAL and HIGH vulnerabilities in the published images.",
        "No fix version exists yet, so a rebuild cannot remove them.",
        "",
        f"Updated by {run_text}.",
        "",
    ]
    if not selected:
        return "\n".join([*head, "No unfixed CRITICAL or HIGH finding."]) + "\n"

    rows = [
        [
            f.cve,
            f.severity,
            f.package,
            f.version,
            f.vuln.get("Status") or "",
            ", ".join(f.sorted_tags()),
        ]
        for f in selected
    ]
    header = ["CVE", "Severity", "Package", "Installed version", "Status", "Tags"]
    lines = head + table(header, [])
    size = sum(len(line) + 1 for line in lines)
    limit = MAX_ISSUE_BODY - ISSUE_BODY_MARGIN
    kept = 0
    for row_line in table(header, rows)[2:]:
        if size + len(row_line) + 1 > limit:
            break
        lines.append(row_line)
        size += len(row_line) + 1
        kept += 1
    if kept < len(rows):
        lines += [
            "",
            (
                f"Table truncated: {len(rows) - kept} more findings are in the "
                f"inventory artifact of {run_text}."
            ),
        ]
    return "\n".join(lines) + "\n"


def read_json(path: Path, what: str) -> dict:
    """Read a JSON file, or raise InputError with the file name."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise InputError(f"Cannot read {what} {path}: {error}") from error


def parse_inputs(values: list[str]) -> dict[str, Path]:
    """Parse the ``<tag>=<path>`` values of ``--input``."""
    inputs: dict[str, Path] = {}
    for value in values:
        tag, sep, path = value.partition("=")
        if not sep or not tag or not path:
            raise InputError(f"--input {value!r} must look like <tag>=<trivy.json>.")
        if tag in inputs:
            raise InputError(f"--input gives tag {tag!r} twice.")
        inputs[tag] = Path(path)
    return inputs


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    """Parse the command line."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--input",
        action="append",
        default=[],
        metavar="TAG=PATH",
        help="Trivy JSON report of one tag. Repeat for each tag.",
    )
    parser.add_argument(
        "--expected",
        required=True,
        help="Comma-separated tags that must each have an input.",
    )
    parser.add_argument(
        "--rules", required=True, type=Path, help="Upstream-only rules file."
    )
    parser.add_argument(
        "--previous",
        type=Path,
        help="Inventory of the previous run. Omit it when there is none.",
    )
    parser.add_argument(
        "--out-dir", required=True, type=Path, help="Folder for the outputs."
    )
    parser.add_argument(
        "--today",
        type=date.fromisoformat,
        default=datetime.now(UTC).date(),
        help="Date that decides whether a rule has expired (default: today, UTC).",
    )
    return parser.parse_args(argv)


def write(path: Path, text: str) -> None:
    """Write a UTF-8 text file."""
    path.write_text(text, encoding="utf-8")


def write_json(path: Path, data: dict) -> None:
    """Write a JSON file with a final newline."""
    write(path, json.dumps(data, indent=2, sort_keys=True) + "\n")


def run(args: argparse.Namespace) -> int:
    """Merge, classify and write every output. Return the exit code."""
    inputs = parse_inputs(args.input)
    expected = [tag.strip() for tag in args.expected.split(",") if tag.strip()]
    missing = [tag for tag in expected if tag not in inputs]
    if missing:
        print(
            f"error: no scan result for expected tags: {', '.join(missing)}. "
            "Upload would close real alerts as fixed.",
            file=sys.stderr,
        )
        return EXIT_UNSAFE_UPLOAD

    rules_data = read_json(args.rules, "rules file")
    rules = validate_rules(rules_data.get("rules") or [])
    expired = [rule for rule in rules if rule_expired(rule, args.today)]
    for rule in expired:
        print(
            f"warning: upstream-only rule {rule['id']} expired on "
            f"{rule['expires']} and no longer filters findings.",
            file=sys.stderr,
        )

    previous = None
    if args.previous is not None:
        if args.previous.exists():
            previous = read_json(args.previous, "previous inventory")
        else:
            print(
                f"warning: previous inventory {args.previous} does not exist; "
                "new findings are not computed.",
                file=sys.stderr,
            )

    reports = {tag: read_json(path, "Trivy report") for tag, path in inputs.items()}
    findings = merge(reports)
    for finding in findings:
        finding.cls = classify(finding.vuln, rules, args.today)
        if finding.cls == "upstream-only":
            finding.rule = matching_rule(finding.vuln, rules, args.today)
    suppressed = merge_suppressed(reports)
    new = new_keys(findings, previous)

    args.out_dir.mkdir(parents=True, exist_ok=True)
    generated = datetime.now(UTC).replace(microsecond=0)
    write_json(
        args.out_dir / "inventory.json",
        build_inventory(findings, suppressed, expired, generated),
    )
    write(
        args.out_dir / "summary.md",
        build_summary(sorted(inputs), findings, suppressed, expired, new),
    )

    sarif = build_sarif(findings)
    count = len(sarif["runs"][0]["results"])
    if count > MAX_SARIF_RESULTS:
        print(
            f"error: the SARIF would hold {count} results, above the limit of "
            f"{MAX_SARIF_RESULTS}. Check the filters before upload.",
            file=sys.stderr,
        )
        return EXIT_UNSAFE_UPLOAD

    write_json(args.out_dir / "trivy.sarif", sarif)
    write(args.out_dir / "issue.md", build_issue(findings, run_url()))
    write(
        args.out_dir / "new-critical.txt",
        "".join(f"{cve}\n" for cve in new_critical(findings, new)),
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the command line and return the exit code."""
    args = parse_args(argv)
    try:
        return run(args)
    except InputError as error:
        print(f"error: {error}", file=sys.stderr)
        return EXIT_INPUT_ERROR


if __name__ == "__main__":
    sys.exit(main())
