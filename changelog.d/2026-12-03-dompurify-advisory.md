### Security — Swagger UI: a new DOMPurify advisory, not reachable here, accepted until 2027-02-26

The API explorer at `/docs` bundles Swagger UI, which bundles DOMPurify 3.4.17.
GHSA-qm7q-q8h9-jg8q (CVE-2026-140391, moderate, published 2026-12-03) is a
bypass of DOMPurify's `SAFE_FOR_TEMPLATES` option: its output can reassemble
into a template expression when the browser parses it again, which a template
engine such as Vue or AngularJS then runs. Swagger UI's only `sanitize()` call
leaves that option off and inserts the result via React's
`dangerouslySetInnerHTML`, and no template engine runs on `/docs`, so the
bypass is not reachable here; the explorer also renders only this server's own
OpenAPI schema. Since then the OSV check of the vendored code fails every
build.

- The check accepts the advisory for DOMPurify 3.4.17 through 2027-02-26;
  after that date it fails again, so the exception gets a second look.
  `docs/security-overview.md` lists the acceptance.
- The date allows for a winter pause like the last one: Swagger UI released
  nothing from 2025-12-11 to 2026-02-16, and its development branch still
  locks DOMPurify 3.4.17.
- No Swagger UI release bundles DOMPurify 3.4.18 or later yet: 5.36.0, the
  latest, still ships 3.4.17.
- Tests keep the reasoning true: the bundle has exactly one `sanitize(s, {…})`
  call with a literal config, and names `SAFE_FOR_TEMPLATES` and `setConfig` only
  where DOMPurify reads its options and defines `setConfig`; the security
  overview's row carries the review date.
