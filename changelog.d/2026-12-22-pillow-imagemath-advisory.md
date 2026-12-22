### Security — CVE-2026-137940 (Pillow ImageMath) not reachable, ignored until a fix

`pip-audit` began flagging `pillow==13.0.0` for CVE-2026-137940
(GHSA-rr9w-vmjp-9cg9, moderate, CVSS 4.0 5.7), which turned the required
`lint-and-test` check red on every pull request; the next run on `main`
would fail the same way. Pillow's `ImageMath` checks its integer division
and modulo for a zero divisor but not for `INT32_MIN` divided by `-1`,
which raises a hardware exception and ends the process. No Pillow release
fixes it yet.

FileMorph never calls `ImageMath`, Pillow 13.0.0 calls it nowhere itself,
and neither does any other locked package that imports Pillow, so the
advisory is not reachable here. CI ignores it in both audits of
`requirements.lock`, against PyPI's feed and OSV, on every build and in the
weekly `deps-latest` run, with that reasoning next to the `pip-audit` step;
`docs/security-overview.md` lists it among the accepted advisories. A test
fails if FileMorph starts calling `ImageMath` or the lockfile moves off
Pillow 13.0.0 while the ignore stands. The ignore goes with the first
Pillow release that fixes the advisory and is reviewed on 2027-01-21 and
at each release.
