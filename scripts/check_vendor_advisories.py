#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check the vendored browser code against the OSV advisory database.

pip-audit and Dependabot do not see the browser code vendored under
app/static/vendor/ (listed in its manifest.json), so this script asks OSV
(https://osv.dev, ecosystem npm) about every package@version the manifest
ships, plus the libraries a file's "bundles" field names.
Libraries built into a file but not named there are not checked.

Blocking like pip-audit: an advisory fails the check unless ACCEPTED lists it
for that package and version, with a reason and a review date. An acceptance
holds through its review date and fails again afterwards, so an exception
cannot outlive its reason unnoticed (docs/patch-policy.md). In its last two
weeks it prints a GitHub warning annotation, so the date is seen in time.

Exit codes: 0 no advisory, or all accepted; 1 an advisory that is not
accepted or whose review date has passed; 2 the check could not run
(manifest unreadable, OSV unreachable, or an OSV answer that is paginated,
incomplete or malformed - never read as "no advisory").
"""

from __future__ import annotations

import datetime as dt
import json
import sys
import urllib.request
from pathlib import Path

MANIFEST = Path(__file__).resolve().parents[1] / "app" / "static" / "vendor" / "manifest.json"
OSV_QUERYBATCH = "https://api.osv.dev/v1/querybatch"

# Advisories accepted for now: the package and version they hit, why they do
# not apply or cannot be fixed yet, and the date by which to look again. Each
# entry: {"id": "GHSA-…", "package": …, "version": …, "reason": … (ASCII),
# "review_by": "YYYY-MM-DD"}.
ACCEPTED: list[dict[str, str]] = [
    {
        "id": "GHSA-qm7q-q8h9-jg8q",
        "package": "dompurify",
        "version": "3.4.17",
        "reason": (
            "Moderate; needs SAFE_FOR_TEMPLATES plus a template engine (Vue, AngularJS) "
            "compiling the sanitized DOM. Swagger UI's only sanitize() call leaves that "
            "option off and inserts the result via React's dangerouslySetInnerHTML; /docs "
            "runs no template engine. No swagger-ui-dist release bundles DOMPurify 3.4.18 "
            "or later yet (5.36.0 ships 3.4.17). Maintainer decision 2026-12-03; review "
            "date moved to 2027-02-26 on 2026-12-05 (Swagger UI winter pause)."
        ),
        "review_by": "2027-02-26",
    },
    {
        "id": "GHSA-hrxw-jjj6-2g2j",
        "package": "dompurify",
        "version": "3.4.17",
        "reason": (
            "High; a SAFE_FOR_TEMPLATES bypass through a nested <form>, the variant of "
            "GHSA-qm7q-q8h9-jg8q that still works on DOMPurify 3.4.18; fixed from 3.5.0 "
            "on. Needs that option plus a template engine (Vue, AngularJS) compiling the "
            "sanitized DOM. Swagger UI's only sanitize() call leaves the option off and "
            "forbids <form>, inserting the result via React's dangerouslySetInnerHTML; "
            "/docs runs no template engine. No swagger-ui-dist release bundles DOMPurify "
            "3.5.0 or later yet (5.36.0 ships 3.4.17). Longer than the policy's 30 days "
            "for High: those apply to confirmed issues, and none is reachable here. "
            "Maintainer decision 2026-12-05."
        ),
        "review_by": "2027-02-26",
    },
]


def packages(manifest: dict) -> list[tuple[str, str]]:
    """Every distinct (package, version) the manifest names, bundles included."""
    found = set()
    for entry in manifest["files"]:
        found.add((entry["package"], entry["version"]))
        bundles = entry.get("bundles", {})
        if not isinstance(bundles, dict):
            raise ValueError(f"'bundles' of {entry['package']} is not an object")
        found.update(bundles.items())
    return sorted(found)


def query_osv(pkgs: list[tuple[str, str]]) -> dict[tuple[str, str], list[str]]:
    """Advisory ids per (package, version), from one OSV batch query.

    Raises ValueError for any answer that cannot be read as complete: a
    missing or short result list, a paginated result (next_page_token) or a
    malformed entry. A partial answer must never pass as "no advisory".
    """
    queries = [{"package": {"name": name, "ecosystem": "npm"}, "version": v} for name, v in pkgs]
    request = urllib.request.Request(
        OSV_QUERYBATCH,
        data=json.dumps({"queries": queries}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        payload = json.load(response)
    results = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(results, list) or len(results) != len(pkgs):
        raise ValueError(f"OSV answer has no result list for the {len(pkgs)} queries")
    advisories = {}
    for (name, version), result in zip(pkgs, results):
        if not isinstance(result, dict) or result.get("next_page_token"):
            raise ValueError(f"OSV answer for {name}@{version} is paginated or malformed")
        vulns = result.get("vulns", [])
        if not isinstance(vulns, list) or not all(
            isinstance(vuln, dict) and isinstance(vuln.get("id"), str) for vuln in vulns
        ):
            raise ValueError(f"OSV answer for {name}@{version} is malformed")
        advisories[(name, version)] = sorted(vuln["id"] for vuln in vulns)
    return advisories


def run(manifest: dict, fetch, today: dt.date, accepted: list[dict]) -> tuple[int, list[str]]:
    """Exit code and report lines for one check."""
    try:
        pkgs = packages(manifest)
        findings = fetch(pkgs)
    except Exception as exc:  # noqa: BLE001 - fail closed: anything that stops the check is exit 2
        return 2, [f"ERROR: the check could not run: {exc!r}"]

    by_key = {(a["package"], a["version"], a["id"]): a for a in accepted}
    used: set[tuple[str, str, str]] = set()
    lines = ["Checked against OSV: " + ", ".join(f"{name}@{v}" for name, v in pkgs)]
    failing = []
    for (name, version), ids in sorted(findings.items()):
        for vuln_id in ids:
            where = f"{name}@{version}: {vuln_id} (https://osv.dev/vulnerability/{vuln_id})"
            acceptance = by_key.get((name, version, vuln_id))
            if acceptance is None:
                failing.append(f"FAIL: {where} is not accepted")
                continue
            used.add((name, version, vuln_id))
            review_by = dt.date.fromisoformat(acceptance["review_by"])
            if review_by < today:
                failing.append(f"FAIL: {where} review date {review_by} has passed")
            else:
                lines.append(f"accepted until {review_by}: {where} - {acceptance['reason']}")
                # Two weeks ahead, a yellow annotation on the run: on 2026-11-02
                # an acceptance ran out unnoticed and turned main red.
                days_left = (review_by - today).days
                if days_left <= 14:
                    lines.append(
                        f"::warning::{where} is accepted through {review_by} "
                        f"({days_left} more day(s)); after that this check fails"
                    )
    for name, version, vuln_id in sorted(set(by_key) - used):
        lines.append(
            f"note: {vuln_id} for {name}@{version} is no longer reported; remove it from ACCEPTED"
        )
    lines.extend(failing)
    return (1 if failing else 0), lines


def main() -> int:
    try:
        manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"ERROR: could not read {MANIFEST}: {exc}", file=sys.stderr)
        return 2
    today = dt.datetime.now(dt.timezone.utc).date()
    code, lines = run(manifest, query_osv, today, ACCEPTED)
    for line in lines:
        print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
