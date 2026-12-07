### Security — Swagger UI: a second DOMPurify advisory (High), not reachable here, accepted until 2027-02-26

GHSA-hrxw-jjj6-2g2j (CVE-2026-144292, high, published 2026-12-03) shows that
the nested-`<form>` variant of GHSA-qm7q-q8h9-jg8q still bypasses DOMPurify's
`SAFE_FOR_TEMPLATES` option in DOMPurify 3.4.18, the release that fixed that
advisory; DOMPurify 3.5.0 and later fix it. The DOMPurify 3.4.17 inside the
vendored Swagger UI is affected, so the OSV check of the vendored code failed
every build again. It is not reachable here for the same reasons as
GHSA-qm7q-q8h9-jg8q: Swagger UI's only `sanitize()` call leaves the option off,
no template engine runs on `/docs`, and that call also forbids `<form>`.

- The check accepts the advisory for DOMPurify 3.4.17 through 2027-02-26, the
  same date as GHSA-qm7q-q8h9-jg8q: one Swagger UI release with DOMPurify 3.5.0
  or later clears both. No release does yet (5.36.0 ships 3.4.17).
- That is longer than the 30 days `docs/patch-policy.md` sets for High. Those
  apply to confirmed issues; the review found none reachable here, and no
  Swagger UI release ships the fix yet.
- Tests now also check that Swagger UI's `sanitize()` call forbids `<form>`
  and that `/docs` loads no script besides the Swagger UI bundle and its start
  script.
