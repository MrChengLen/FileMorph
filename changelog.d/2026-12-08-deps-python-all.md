### Changed — dependency batch: uvicorn 0.56, cryptography 51, SQLAlchemy 2.1.10 and smaller updates

Dependabot's weekly `python-all` group (#371) lands in one pull request, with
`requirements.lock` recompiled through the `deps-lock` workflow. FastAPI,
pillow-heif and pypdf are in the Security entry. Dependabot raises the floors
in `requirements.txt` only to releases past the three-day cooldown in
`.github/dependabot.yml`, but `deps-lock` keeps none: where a locked version
falls below a raised floor, it takes the newest release. When it compiled the
lock on 2026-12-07, it took six versions less than three days old: FastAPI
0.165.2, uvicorn 0.56.0, pikepdf 10.18.4, SQLAlchemy 2.1.10, OpenTelemetry
API 1.46.1 and pypdf 7.3.0, which 7.3.1 has since replaced on purpose. What
the image ships now:

- **uvicorn 0.56.0** (from 0.54.0) adds `--limit-connection-max-age`, off by
  default; 0.55.0 drops Python 3.10. The image's start command stays as it is.
- **cryptography 51.0.1** (from 50.0.2) bundles OpenSSL 4.1.1. FileMorph uses
  it only through pypdf, which needs it to open AES-encrypted PDFs.
- **SQLAlchemy 2.1.10** (from 2.1.8) fixes GHSA-r8f3-r58r-x62g, rated high,
  which needs untrusted input as an SQL identifier or inline value together
  with a schema translation map or the SQL Server, psycopg2 or PyMySQL
  driver. FileMorph uses asyncpg and no schema translation map.
- **Markdown 3.11.4** (from 3.11.3) fixes several cases of quadratic
  processing time, among them in the `tables` and `fenced_code` extensions,
  which Markdown → HTML and Markdown → PDF use. A deeply nested list now
  stops nesting before Python's recursion limit instead of failing.
- python-multipart 0.0.34 (from 0.0.33), which parses uploads for Starlette,
  now recognizes and checks the padding after a part boundary.
- Smaller updates: Babel 2.19.0, whose version is in the header of
  `locale/messages.pot`, bcrypt 5.1.0, certifi 2026.11.20, email-validator
  2.4.0, OpenTelemetry API 1.46.1, pikepdf 10.18.4, Pydantic 2.14.4 with
  pydantic-core 2.50.5, pydantic-settings 2.16.4 and ReportLab 5.1.3.

Development tools: ruff 0.17.6, uv 0.13.12 (`requirements-uv.lock`
regenerated), which has the fix for GHSA-vjvj-3m3f-fgmm (rated low), and
httpx 0.29.0.
