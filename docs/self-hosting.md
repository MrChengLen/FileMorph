# Self-Hosting Guide

FileMorph is designed to be self-hosted. This guide covers production deployments with Docker,
reverse proxy setup (Caddy or nginx), HTTPS/SSL, and operational best practices.

---

## Why self-host?

- **Data privacy (DSGVO / GDPR)**: Files never leave your own infrastructure
- **Limits you control**: The per-IP rate limits and tier caps ship with the code and apply to your instance too — change them in the `@limiter.limit(...)` decorators in `app/api/routes/*.py` and in `app/core/quotas.py`, and pick the tier your API keys get with `API_KEYS_FILE_TIER` ([Limits on a Community Edition instance](#limits-on-a-community-edition-instance))
- **Custom access**: Issue API keys to your own users or services
- **Integration**: Run FileMorph inside your existing network, accessible only to internal services

---

## Production setup with Docker

### 1. Clone and configure

```bash
git clone https://github.com/MrChengLen/FileMorph.git
cd FileMorph
cp .env.example .env
```

Edit `.env` for production:

```env
# APP_HOST / APP_PORT below have no effect on this Docker setup — the
# container's entrypoint always starts uvicorn on 0.0.0.0:8000 regardless
# of what's in .env. They only matter for `python run.py` (the PyInstaller
# / direct-Python entry point). To change the port Docker publishes, edit
# the host side of `ports:` in docker-compose.yml instead (e.g. "8080:8000").
APP_HOST=0.0.0.0
APP_PORT=8000
APP_DEBUG=false

API_KEYS_FILE=data/api_keys.json
# Tier for those keys: anonymous (default), free, pro, business or enterprise.
# See "Limits on a Community Edition instance" below.
API_KEYS_FILE_TIER=anonymous

MAX_UPLOAD_SIZE_MB=100

# Restrict to your own domain in production
CORS_ORIGINS=https://yourapp.example.com,https://portal.example.com

# Public canonical URL — used in the sitemap, canonical/og:url tags,
# JSON-LD, the home page's curl example, and (Cloud Edition) the links
# built into transactional email.
APP_BASE_URL=https://yourapp.example.com

# RFC 9116 security.txt / /security contact. Override this to your own
# disclosure address; the default points at the upstream project.
SECURITY_CONTACT_EMAIL=security@yourapp.example.com

# Optional: route heavy upload POSTs (convert/compress, single + batch) through
# a separate subdomain. Empty string = same-origin (default, simplest). Set
# only when the main site sits behind a proxy that caps request bodies and
# uploads must bypass it via a tunnel subdomain. The browser then cross-origins
# those POSTs to the listed URL; `CORS_ORIGINS` must include the main site
# origin so the preflight passes. Format-list GET + auth stay same-origin.
API_BASE_URL=

# Default UI locale for visitors with no signal (no cookie, no
# Accept-Language match, no /de|/en URL prefix). Upstream defaults to `de`
# (Hamburg-based operator). Self-hosters targeting an EN-first audience
# can flip this to `en` to render unprefixed routes (`/`, `/pricing`, …)
# in English. Supported values: `de`, `en`. The /de/... and /en/...
# prefixed routes always render in their respective locale regardless.
LANG_DEFAULT=de
```

### 2. Start the container

```bash
docker compose up -d
```

This builds and runs the **slim** image locally (~150 MB). With no
`image:` key in `docker-compose.yml`, Compose names the built image
after your project directory (e.g. `filemorph-filemorph:latest` if you
cloned into `FileMorph/`) — run `docker compose images` if you need
the exact local tag. For Word documents with footnotes, headers,
multi-section layout, or table-of-contents, see the
[office image variant](#image-variants) below.

The image starts its own init, `tini`, as PID 1. Leave Docker's init off
for FileMorph: no `--init` or `init: true`, and `init: false` if the
daemon's `daemon.json` turns it on for all containers. An entrypoint of
your own replaces the image's and drops tini; keep
`/usr/bin/env -- /usr/bin/tini -e 143 --` in front of your command.

### 3. Generate API keys

```bash
docker compose exec filemorph python scripts/generate_api_key.py
```

The key is stored as a hash in `./data/api_keys.json` (bind-mounted into the container).

### 4. Verify

```bash
curl http://localhost:8000/api/v1/health
```

### 5. Set up outgoing email (once)

The contact form (`/contact`, linked from the footer) sends
each message to your inbox by email. Without SMTP it cannot: it tells visitors
that sending is not set up and offers your address instead. Set the `SMTP_*`
variables and `CONTACT_FORM_RECIPIENT_EMAIL` in `.env`, restart the container
and send yourself a test message through `/contact` — the walk-through,
provider examples and a verification step are in
[`docs/email-setup.md`](email-setup.md). The Cloud Edition's password resets,
verification and cancellation confirmations use the same settings.

### 6. Add your legal pages

FileMorph ships no imprint, privacy policy or terms of use: they name the
operator and say what the operator does with visitors' data, so each instance
needs texts of its own. Until you add them, `/impressum`, `/privacy` and
`/terms` answer 404 and nothing links to them, and the log says so at start-up.
Whether you must publish them depends on where and how you run the instance
(in Germany, for example, § 5 DDG and Art. 13 GDPR).

Put one HTML file per page and language in a folder, mount it read-only and
point `OPERATOR_PAGES_DIR` at it:

```env
# .env
OPERATOR_PAGES_DIR=/app/legal-pages
```

```yaml
# docker-compose.yml, service filemorph (the line is there, commented out)
    volumes:
      - ./legal-pages:/app/legal-pages:ro
```

| File | Page |
|---|---|
| `impressum.de.html`, `impressum.en.html` | imprint, `/impressum` (`/en/imprint`) |
| `privacy.de.html`, `privacy.en.html` | privacy policy, `/privacy` |
| `terms.de.html`, `terms.en.html` | terms of use, `/terms` |

- **One language is enough.** A page exists as soon as it has a file in one
  language; visitors in the other language get that text. The footer, the
  sign-up and contact forms, the cookie notice and the note under each upload
  button link only to pages that exist.
- **Only the page's content.** Each file is plain HTML in UTF-8, at most
  512 KiB, without `<html>`, `<head>`, `<body>` or `<h1>`: FileMorph renders
  the heading and the page around it and styles the elements, so leave out
  `class` and `style`. Use:
  - `<section>` with an `<h2>` for each part, and a `<section>` with an `<h3>`
    inside it for a subsection;
  - `<p>`, `<ul>` or `<ol>` with `<li>`, `<a>`, `<strong>`, `<em>`, `<code>`,
    `<small>`, `<br>` and `<address>`;
  - `<aside>` for a highlighted box, such as the right to object, and a
    `<footer>` at the end for a closing note.
- **The line under the heading.** A file that opens with
  `<p><small>…</small></p>`, such as the date of the text, shows it under
  the page heading.
- **Anchors.** The cookie notice links to `/privacy#cookies`: give that
  section `id="cookies"`.
- **Yours, as they are.** FileMorph inserts the files unchanged, like the
  values in your `.env`, so put there only HTML you wrote or checked: the
  Content Security Policy stops an inline script, not a form, a redirect or
  a link. An edited file shows on the next page view, without a restart, and
  so does one whose permissions you fixed. A file that is empty, larger than
  512 KiB, not UTF-8, not readable for the container's user or a link to a
  file outside the folder is skipped, with a warning in the log.

---

## Image variants

FileMorph ships in two image flavours so self-hosters can match the
attack surface and disk footprint to what they actually convert.

### `filemorph:latest` — slim image

The default. ~150 MB. Includes ffmpeg, Cairo / Pango (for WeasyPrint),
Ghostscript (for the PDF/A-2b re-render path), and the pure-Python
conversion stack. Use this image when your deployment:

- converts images, audio, video, markdown, or txt; or
- accepts the mammoth-based fidelity ceiling for DOCX → PDF (no
  footnotes / headers / footers / multi-section layout / TOC).

```yaml
# docker-compose.yml — default, builds the slim image
services:
  filemorph:
    build: { context: ., target: base }
    # or, to skip the local build and pull the pre-built image instead:
    # image: ghcr.io/mrchenglen/filemorph:latest
```

### `filemorph:office` — high-fidelity DOCX → PDF

Adds LibreOffice headless + OFL Calibri/Arial/Times-metric fonts on
top of the slim image. ~430 MB. Use this image when:

- your deployment converts Word documents with footnotes, headers,
  footers, table-of-contents, multi-section layout, multi-level
  numbered lists, OLE objects, or equations; or
- you are running the **Compliance Edition** for Behörden / Kanzleien /
  Klinik buyers — Word-grade fidelity is part of the trust contract
  there.

The complexity router auto-detects which engine each DOCX needs (see
[`docs/formats.md`](./formats.md#notes-on-docx--pdf)); simple
documents still take the fast pure-Python path.

```bash
# Pre-built image:
docker pull ghcr.io/mrchenglen/filemorph:office

# Or layer the office overlay on top of the default compose:
docker compose -f docker-compose.yml -f docker-compose.office.yml up -d
```

The engine defaults to `FILEMORPH_OFFICE_ENGINE=auto` (route complex
DOCX through LibreOffice, simple ones through mammoth); the overlay
deliberately doesn't set it, so your `.env` decides. To force every
conversion through LibreOffice, set `FILEMORPH_OFFICE_ENGINE=libreoffice`
in your `.env` (recommended in the office image when you never want the
fallback — it makes a missing `soffice` fail loud instead of silently
degrading).

`OFFICE_SUBPROCESS_TIMEOUT_SECONDS` (default `60`) bounds how long a
single `soffice --convert-to` call may run before it is killed, together
with LibreOffice's worker process (`soffice.bin`) — raise it if you
regularly convert long, complex Word documents on a slower host. Ignored
when `FILEMORPH_OFFICE_ENGINE=mammoth`.

### Verifying signatures

Both images are cosign-signed (keyless OIDC, no long-lived signing
key). After pulling a release, verify the digest `docker pull` printed
(`Digest: sha256:…`):

```bash
docker pull ghcr.io/mrchenglen/filemorph:X.Y.Z-office
cosign verify ghcr.io/mrchenglen/filemorph@sha256:<digest> \
  --certificate-identity 'https://github.com/MrChengLen/FileMorph/.github/workflows/docker.yml@refs/tags/vX.Y.Z' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

The identity admits only `docker.yml` running for the release tag
`vX.Y.Z`, which builds both images (`X.Y.Z` and `X.Y.Z-office`).
`:latest` and `:office` move with every new build, so pin a release's
digest.
See [`docs/release-signing.md`](./release-signing.md) for the full
trust chain (cosign images + GPG-signed Git tags).

---

## Reproducible builds

If you build the image yourself rather than pulling it, the build installs
from `requirements.lock` — not `requirements.txt`:

```dockerfile
COPY requirements.lock .
RUN pip install --require-hashes -r requirements.lock
```

`requirements.lock` is compiled by `uv pip compile --generate-hashes` and pins
every direct and transitive dependency to an exact version plus its wheel
hash. `--require-hashes` makes pip refuse anything unpinned or unhashed, so
two builds of the same commit install byte-identical dependencies, and a
wheel that was re-uploaded or tampered with upstream fails the check rather
than being installed.

Two consequences worth knowing:

- **The lockfile targets one Python version.** It is resolved for the version
  the base image ships (`FROM python:3.14-slim-trixie@sha256:...`), because
  environment markers resolve differently per version. You do not need that
  interpreter installed to regenerate it — `--python-version` resolves for it
  from any Python:

  ```bash
  uv pip compile --generate-hashes --python-version 3.14 --python-platform x86_64-unknown-linux-gnu --output-file requirements.lock requirements.txt
  ```

  `scripts/check_python_version.py` gates that the image, the CI workflows and
  the lockfile all name one version.
- **Editing `requirements.txt` is not enough.** Recompile the lockfile too,
  or the build keeps installing the old set. CI's `lockfile-drift` job fails
  on divergence and uploads the correct lockfile; the `deps-lock` workflow
  regenerates and commits it.

If you pull the published image instead, you get a stronger guarantee without
building anything: images are digest-addressed and signed with cosign. Pin the
digest rather than a tag, and verify it as shown under
[Verifying signatures](#verifying-signatures) above.

### Building without Compose

`.dockerignore` keeps `.env*` files, the contents of `data/` (the local
API-key store) and other local-only files such as `.git` out of the build
context, so a self-built image doesn't bake those in. It is a deny-list,
though: anything else in the folder you build from — a private key, a
database dump — is still copied into the image (the runtime stage runs
`COPY . .`), so build from a clean checkout before you share an image.
Two consequences if you build and run without `docker compose`:

- A plain `docker run` needs `--env-file .env` (or `-e` per variable)
  and a volume for `./data:/app/data` — neither is baked into the
  image the way it might have been from an image built before this
  `.dockerignore` fix landed.
- If you previously built and distributed a custom image from an
  older checkout, rotate any secrets that image might have baked in
  (`.env` values, `data/api_keys.json`) — pulling the current
  `Dockerfile` and rebuilding does not retroactively scrub an image
  you already shared.

## Cloud Edition overlay (accounts, billing, admin cockpit)

The setup above is Community Edition: single container, no database,
no accounts. Its web interface has no **Sign In** link, the account
pages (`/login`, `/register`, `/dashboard`, …) answer 404, and the home
page's developer section links [API Key management](#api-key-management)
instead of a sign-up form. Layering `docker-compose.cloud.yml` on top adds a
Postgres service and switches the app into Cloud-Edition mode
(registration, JWT login, [passkeys](#passkeys), the admin cockpit, and —
with `STRIPE_*` set — billing):

```bash
docker compose -f docker-compose.yml -f docker-compose.cloud.yml up -d
```

Two `.env` variables you must set explicitly before this goes anywhere
near production:

- **`POSTGRES_PASSWORD`** — `docker-compose.cloud.yml` falls back to
  the literal `changeme` when this is unset or empty. Set a strong
  random value.
- **`JWT_SECRET`** — required for the account/login features. The
  overlay has no fallback for it, and the app refuses to start with a
  short or published value; see
  [JWT secret (Cloud Edition)](#jwt-secret-cloud-edition) below.

The overlay derives `DATABASE_URL` from `POSTGRES_PASSWORD`
automatically (`postgresql+asyncpg://filemorph:***@postgres/filemorph`);
you only need to set the password. That login is the database superuser;
[Without the database superuser](#without-the-database-superuser) below
switches the app to a role with fewer rights, which is recommended. The
overlay's `postgres` service runs with `no-new-privileges`, only the four
capabilities its entrypoint needs, a process limit and no core dumps.
To point at a database you run
yourself instead of the bundled container, edit the `DATABASE_URL` line
in the overlay (or in a copy of it) and remove both the `postgres`
service and the `depends_on` entry under `filemorph`. Setting
`DATABASE_URL` in `.env` does not work: the overlay's own
`environment:` value takes precedence over `env_file`. See
[`docs/installation.md`](installation.md) "Method 2" for the full
first-boot walkthrough (migrations, the legacy single-user key, what
`/register` and `/cockpit` need).

### Without the database superuser

The postgres image makes `POSTGRES_USER` (`filemorph`) a superuser, and by
default the app logs in as it. A superuser can run programs in the database
container (`COPY … FROM PROGRAM`) and read its files, so whoever gets hold of
the app's database login — through a break-in into the app container or an
SQL injection — could do the same. Give the app a role of its own: it owns
FileMorph's tables, so the migrations still run at every start, but it is no
superuser. FileMorph's migrations need nothing more; CI runs them as such a
role.

The overlay switches on a single variable: while `POSTGRES_APP_PASSWORD` is
not in `.env`, the app logs in as `filemorph` as before; once it is, as
`filemorph_app` with that password. The steps work on a new and on an
existing volume. Run them in one shell session, in the directory with your
`.env`; the app keeps running as before until step 2.

1. Create the role with a new password and hand it FileMorph's tables. This
   runs in one transaction: either everything changes or nothing does. The
   password reaches `psql` through the environment and stays out of `.env`
   until step 2, and the session logs no statement. Running it again does no
   harm (with a new password, so do step 2 after it). Expected: a `NOTICE`
   with the number of objects it moved (0 on a second run), then `done`. On
   `lock timeout` or `statement timeout`, a request held a table: nothing
   changed, run it again a minute later.

   ```bash
   pw="$(openssl rand -hex 32)"
   POSTGRES_APP_PASSWORD="$pw" \
     docker compose -f docker-compose.yml -f docker-compose.cloud.yml exec -T -e POSTGRES_APP_PASSWORD \
     postgres psql -U filemorph -d filemorph -q -v ON_ERROR_STOP=1 <<'SQL'
   -- Only pg_catalog: nothing in public can stand in for a function or operator.
   SET search_path = pg_catalog, pg_temp;
   -- One statement below carries the password: log none of them.
   SET log_statement = 'none';
   SET log_min_duration_statement = -1;
   SET log_min_error_statement = panic;
   -- Give up rather than hold the app up: 3 s per table, 10 s per statement.
   SET lock_timeout = '3s';
   SET statement_timeout = '10s';
   \getenv pw POSTGRES_APP_PASSWORD
   \if :{?pw}
   SELECT :'pw' ~ '^[A-Za-z0-9]{16,}$' AS pw_ok \gset
   \else
   \set pw_ok false
   \endif
   \if :pw_ok
   \else
   DO $$ BEGIN RAISE EXCEPTION 'stopped: no password of at least 16 letters and digits'; END $$;
   \endif
   -- A role someone else created could carry memberships or settings.
   SELECT NOT EXISTS (SELECT FROM pg_auth_members m JOIN pg_roles r ON r.oid = m.member
                      WHERE r.rolname = 'filemorph_app') AS no_member \gset
   \if :no_member
   \else
   DO $$ BEGIN RAISE EXCEPTION 'stopped: filemorph_app is a member of another role, check before going on'; END $$;
   \endif
   BEGIN;
   SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'filemorph_app') AS role_missing \gset
   \if :role_missing
   CREATE ROLE filemorph_app;
   \endif
   ALTER ROLE filemorph_app WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD :'pw';
   ALTER ROLE filemorph_app RESET ALL;
   ALTER ROLE filemorph_app IN DATABASE filemorph RESET ALL;
   GRANT CONNECT ON DATABASE filemorph TO filemorph_app;
   GRANT USAGE, CREATE ON SCHEMA public TO filemorph_app;
   DO $$
   DECLARE
       stmt text;
       n int := 0;
   BEGIN
       FOR stmt IN
           -- Tables, views, sequences; indexes, constraints, triggers and the
           -- sequence of a serial column move with their table. Objects of an
           -- extension stay with it.
           SELECT format('ALTER %s %s OWNER TO filemorph_app',
                         CASE c.relkind WHEN 'v' THEN 'VIEW' WHEN 'm' THEN 'MATERIALIZED VIEW'
                                        WHEN 'S' THEN 'SEQUENCE' ELSE 'TABLE' END,
                         c.oid::regclass)
           FROM pg_class c
           WHERE c.relnamespace = 'public'::regnamespace
             AND c.relowner = 'filemorph'::regrole
             AND c.relkind IN ('r', 'p', 'v', 'm', 'S')
             AND NOT EXISTS (
                     SELECT FROM pg_depend d
                     WHERE d.classid = 'pg_class'::regclass AND d.objid = c.oid
                       AND (d.deptype = 'e' OR (c.relkind = 'S' AND d.refclassid = 'pg_class'::regclass
                                                AND d.deptype IN ('a', 'i'))))
           UNION ALL
           -- Enums, domains, ranges, standalone composite types; row, array and
           -- multirange types move with their table, element or range.
           SELECT format('ALTER %s %s OWNER TO filemorph_app',
                         CASE t.typtype WHEN 'd' THEN 'DOMAIN' ELSE 'TYPE' END, t.oid::regtype)
           FROM pg_type t
           WHERE t.typnamespace = 'public'::regnamespace
             AND t.typowner = 'filemorph'::regrole
             AND (t.typtype IN ('e', 'd', 'r')
                  OR (t.typtype = 'c' AND EXISTS (SELECT FROM pg_class r WHERE r.oid = t.typrelid AND r.relkind = 'c')))
             AND NOT EXISTS (SELECT FROM pg_depend d
                             WHERE d.classid = 'pg_type'::regclass AND d.objid = t.oid AND d.deptype = 'e')
           UNION ALL
           -- Functions, procedures, aggregates; a range's constructors stay with it.
           SELECT format('ALTER ROUTINE %s OWNER TO filemorph_app', p.oid::regprocedure)
           FROM pg_proc p
           WHERE p.pronamespace = 'public'::regnamespace
             AND p.proowner = 'filemorph'::regrole
             AND NOT EXISTS (SELECT FROM pg_depend d
                             WHERE d.classid = 'pg_proc'::regclass AND d.objid = p.oid AND d.deptype IN ('e', 'i'))
       LOOP
           EXECUTE stmt;
           n := n + 1;
       END LOOP;
       RAISE NOTICE '% objects now belong to filemorph_app', n;
   END
   $$;
   COMMIT;
   \echo 'done'
   SQL
   ```

2. Switch the app to the role. `up --wait` returns once the containers are
   healthy, and fails if the app cannot log in. The last command prints
   `filemorph_app`.

   ```bash
   printf '\nPOSTGRES_APP_PASSWORD=%s\n' "$pw" >> .env
   docker compose -f docker-compose.yml -f docker-compose.cloud.yml up -d --wait
   docker compose -f docker-compose.yml -f docker-compose.cloud.yml exec -T filemorph sh -c 'u=${DATABASE_URL#*://}; echo "${u%%:*}"' </dev/null
   ```

3. Take the superuser's network login away. Inside the database container
   `filemorph` still logs in without a password (`docker compose … exec
   postgres psql -U filemorph`); from the app container it no longer can,
   whatever `POSTGRES_PASSWORD` says, the default `changeme` included. Tools
   that log in as `filemorph` over the network stop working.

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.cloud.yml exec -T postgres psql -U filemorph -d filemorph -c "ALTER ROLE filemorph PASSWORD NULL" </dev/null
   ```

Then sign in and convert a file.

To go back, give the superuser its password from `.env` again, delete the
`POSTGRES_APP_PASSWORD` line from `.env`, and run
`docker compose -f docker-compose.yml -f docker-compose.cloud.yml up -d --wait`.
The app then logs in as `filemorph`, which may use the tables that now belong
to `filemorph_app`. If `POSTGRES_PASSWORD` is empty in `.env`, set it there
first.

```bash
POSTGRES_PASSWORD="$(sed -n 's/^POSTGRES_PASSWORD=//p' .env | tail -n 1)" \
  docker compose -f docker-compose.yml -f docker-compose.cloud.yml exec -T -e POSTGRES_PASSWORD \
  postgres psql -U filemorph -d filemorph -q -v ON_ERROR_STOP=1 <<'SQL'
SET log_statement = 'none';
SET log_min_error_statement = panic;
\getenv pw POSTGRES_PASSWORD
\if :{?pw}
SELECT :'pw' <> '' AS pw_ok \gset
\else
\set pw_ok false
\endif
\if :pw_ok
\else
DO $$ BEGIN RAISE EXCEPTION 'stopped: set POSTGRES_PASSWORD in .env first'; END $$;
\endif
ALTER ROLE filemorph PASSWORD :'pw';
SQL
```

From then on:

- **Never read or write FileMorph's tables or views as `filemorph`.**
  `filemorph_app` owns them and can attach triggers, rules, defaults and
  functions to them that would run with the superuser's rights. Look at or
  change the data as `filemorph_app`:
  `docker compose -f docker-compose.yml -f docker-compose.cloud.yml exec postgres psql -U filemorph_app -d filemorph`
  (no password inside the container). Use `filemorph` only for roles and
  grants, and start such a session with
  `SET search_path = pg_catalog, pg_temp;`.
- **Backups as `filemorph_app` too:**
  `docker compose … exec -T postgres pg_dump -U filemorph_app -Fc filemorph > filemorph.dump`.
  To restore into a new volume, start only the database (`up -d postgres`),
  do step 1, then
  `docker compose … exec -T postgres pg_restore -U filemorph_app --no-owner --no-acl -d filemorph < filemorph.dump`,
  then steps 2 and 3.
- **A migration that needs a superuser** (`CREATE EXTENSION`,
  `CREATE SCHEMA`, an event trigger) stops the app from starting. FileMorph's
  CI keeps such migrations out; for your own, run that statement once as
  `filemorph` first, an extension into a schema of its own rather than
  `public`.
- **The audit log:** as the owner of `audit_events`, `filemorph_app` can
  switch off its append-only trigger. The role protects the database
  server, not the audit log, against someone holding the app's login.
  With the triggers on, the only deletion they allow is that of entries
  older than three years, which the app runs at start-up and then once
  a day; TRUNCATE is refused.
- **After a suspected compromise** of the app or the database, restore a dump
  from before the incident into a new volume instead of relying on these
  steps: a superuser can leave roles, grants and settings behind that they
  do not remove.

## Reverse proxy (HTTPS)

Place FileMorph behind a reverse proxy to handle SSL termination, domain routing, and request-body limits.

### Option A — Caddy (recommended)

Caddy auto-provisions and renews Let's Encrypt certificates without an extra agent. A
single config file, no certbot, no manual renewal cron. This is the path the FileMorph
team uses in production.

```bash
sudo apt install -y caddy
sudo $EDITOR /etc/caddy/Caddyfile
```

```caddyfile
# /etc/caddy/Caddyfile
filemorph.example.com {
    encode zstd gzip
    request_body {
        max_size 200MB
    }
    reverse_proxy 127.0.0.1:8000 {
        transport http {
            read_timeout  5m
            write_timeout 5m
        }
    }
}
```

```bash
sudo systemctl reload caddy
```

Caddy reads the host from `Caddyfile`, requests an ACME certificate on first hit,
and renews automatically. No further setup. Logs: `journalctl -u caddy -f`.

### Option B — nginx + Certbot

Use nginx if you already have it deployed for other services. Certbot handles certificate
issuance and renewal.

```nginx
# /etc/nginx/sites-available/filemorph

server {
    listen 80;
    server_name filemorph.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name filemorph.example.com;

    ssl_certificate     /etc/letsencrypt/live/filemorph.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/filemorph.example.com/privkey.pem;

    # Increase for large file uploads
    client_max_body_size 200M;

    location / {
        proxy_pass         http://127.0.0.1:8000;
        proxy_set_header   Host $host;
        proxy_set_header   X-Real-IP $remote_addr;
        proxy_set_header   X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header   X-Forwarded-Proto $scheme;

        # Increase timeouts for large file conversions
        proxy_read_timeout 300s;
        proxy_send_timeout 300s;
    }
}
```

Enable and reload:
```bash
sudo ln -s /etc/nginx/sites-available/filemorph /etc/nginx/sites-enabled/
sudo nginx -t
sudo systemctl reload nginx

sudo apt install certbot python3-certbot-nginx
sudo certbot --nginx -d filemorph.example.com
```

Certbot automatically renews certificates every 90 days.

### HSTS behind Docker

The `security_headers` middleware emits `Strict-Transport-Security`
only when the request arrives as HTTPS, which uvicorn derives from the
`X-Forwarded-Proto` header. By default uvicorn honours that header from
`127.0.0.1` only. The proxy configs above do say `127.0.0.1:8000`, but
that is the *host* side of the published port: Docker rewrites the
source address on the way in, so uvicorn inside the container sees the
bridge gateway (`172.x.0.1`) instead. The header is discarded, and
**no HSTS reaches the browser** — even though the proxy is terminating
TLS correctly.

Pick one of the two fixes. Either have the proxy set the header itself,
which keeps uvicorn's default trust boundary intact:

```caddyfile
filemorph.example.com {
    header Strict-Transport-Security "max-age=15552000"
    # ... reverse_proxy as above
}
```

For nginx (Option B), inside the `443` server block. The `always` flag
matters — without it nginx drops the header on 4xx/5xx responses:

```nginx
add_header Strict-Transport-Security "max-age=15552000" always;
```

Or name the peer uvicorn should trust. Put it in `.env` — the compose
file already reads that file, so no image rebuild is needed and the
setting survives upgrades:

```env
FORWARDED_ALLOW_IPS=172.17.0.1
```

That is the Docker bridge gateway, which is the address the container
actually sees. Find yours with:

```bash
docker network inspect bridge -f '{{range .IPAM.Config}}{{.Gateway}}{{end}}'
```

A CIDR range works too — `FORWARDED_ALLOW_IPS=172.16.0.0/12` — if the
gateway address is not stable across recreates.

**Do not set `FORWARDED_ALLOW_IPS=*`.** It does not merely widen the
trust boundary, it changes which hop uvicorn believes: with `*` it
takes the *leftmost* `X-Forwarded-For` entry, and both proxies above
append to the client-supplied header (`$proxy_add_x_forwarded_for` in
nginx, the default in Caddy). Any visitor can then send
`X-Forwarded-For: 1.2.3.4` *through* your proxy and be recorded as that
address — closing port 8000 does not prevent it. `request.client.host`
is the rate-limit key (`app/core/rate_limit.py`) and the anonymous
quota identity, so `*` makes both forgeable. A named address or CIDR
walks the chain from the right and discards the forged prefix.

This route also commits you to the application's fixed
`max-age=31536000; includeSubDomains` — the proxy route lets you pick
the value, this one does not. On an apex domain that locks every
sibling subdomain into HTTPS-only for a year, non-revocably, so prefer
the proxy route unless every subdomain already serves HTTPS
permanently.

Independently of HSTS: the shipped `docker-compose.yml` publishes
`"8000:8000"`, which binds every host interface — the app is reachable
on the server's public IP alongside the proxy. Bind it to loopback
instead, `ports: ["127.0.0.1:8000:8000"]`, so only the local proxy can
reach it.

Either way, verify from outside afterwards — an HSTS policy you believe
is active but never ships is worse than none, because it hides the gap:

```bash
curl -sS -D - -o /dev/null https://filemorph.example.com/ | grep -i strict-transport
```

On the proxy route, where you pick the value, start with a short
`max-age` (`15552000`, six months) and leave `includeSubDomains` off
until every subdomain is confirmed to serve HTTPS permanently.
Browsers cache the policy whichever route you took, so an over-broad
HSTS header cannot be withdrawn by changing the server — it expires
only after `max-age` elapses on each visitor's machine.

### A cache or CDN in front

Scripts and stylesheets are linked as `/static/…?v=<content hash>`. A
request whose version matches the file is cached for a year
(`immutable`); after an update, pages name the new versions, so browsers
fetch the new files at once. A cache in front of FileMorph must keep the
query string in its cache key — the default for Cloudflare, Fastly and
nginx `proxy_cache`. If yours forwards the query string to the app but
leaves it out of the key (for example an AWS CloudFront cache policy
without query strings, combined with an origin request policy that
forwards them, or Cloudflare's "Ignore query string" cache level), an
update hands out the old files under the new versions, and browsers keep
them for a year: a purge empties the cache, not the browsers. Fix the
cache key before you update.

---

## Restrict to internal network only

If FileMorph should only be accessible within your organization (no public internet):

**Option A — Bind to internal IP only**

`APP_HOST` in `.env` has no effect under Docker (see the note under
"Edit `.env` for production" above) — bind the **host** side of the
port mapping in `docker-compose.yml` instead:

```yaml
ports:
  - "192.168.1.50:8000:8000"   # your server's internal IP
```

Running without Docker (`python run.py`), `APP_HOST` in `.env` does
apply directly.

**Option B — Use a firewall**

```bash
# Allow only internal subnet
sudo ufw allow from 192.168.1.0/24 to any port 8000
sudo ufw deny 8000
```

**Option C — Docker network only** (FileMorph as a microservice)

```yaml
# docker-compose.yml — no port exposed externally
services:
  filemorph:
    build:
      context: .
      target: base   # omit this and Docker builds the last stage (office, ~280 MB larger)
    expose:
      - "8000"          # accessible only within Docker network
    networks:
      - internal

  your-app:
    image: your-app
    networks:
      - internal

networks:
  internal:
    driver: bridge
```

Your application calls FileMorph at `http://filemorph:8000` (Docker service name).

**Rate limits on an internal IPv6 network:** FileMorph counts an IPv6
client per /64 network, the block one internet connection usually gets
(see [Rate Limiting](./api-reference.md#rate-limiting)). On an internal
network one /64 often spans a whole office segment, so its devices share
one budget, as they would behind one IPv4 address. That includes the cap
on simultaneous conversions for everyone who is not signed in; signed-in
users count per account there (see *Capacity tuning* below). Signing in
with a password, signing in with a passkey, registering, finishing a
registration from its link, a password reset request and the contact and
cancellation forms also count per /48, on an internal network usually the
whole site (a ULA prefix such as `fd12:3456:789a::/48` is one), so everyone
there shares those seven budgets — 20 sign-ins a minute, for example. If
that is too tight, let people reach the instance over IPv4, where each device
keeps its own address, or raise the limits: the per-minute ones in the
route decorators (`@limiter.limit(...)` in `app/api/routes/*.py`), the
simultaneous conversions per tier in `app/core/quotas.py`. A refusal by
a route's limit is counted per day by route and budget
(`refused.<route>.<budget>` in the `daily_metrics` table, with
`METRICS_ENABLED`; `<route>` is the route's function name, as in
`refused.convert_file.ip`); the cockpit shows the refused sign-ins per
budget under "Anonymous analytics", so a sign-in budget that is too
tight shows up there.

---

## Monitoring & metrics

FileMorph exposes Prometheus metrics at **`GET /api/v1/metrics`** when
`METRICS_ENABLED=true` (the default). Set `METRICS_ENABLED=false` to
remove the endpoint entirely on a single-tenant deployment that doesn't
run Prometheus — when disabled, no instrumentation is attached and the
route returns 404.

### What's exposed

| Metric family | Type | Labels | Use |
|---|---|---|---|
| `http_requests_total` | counter | `handler`, `method`, `status` | Throughput + error rate per route |
| `http_request_duration_seconds` | histogram | `handler`, `method` | Latency percentiles (p50/p95/p99) |
| `filemorph_conversions_total` | counter | `operation`, `src`, `tgt`, `status` | Per-format-pair conversion KPIs |

The endpoint emits only aggregate counters and timings — never file
contents, user identifiers, or secrets.

**Cardinality is bounded.** `src` / `tgt` come from user input, so any
format not in the converter registry collapses to `other`. The label
space is therefore `operations × (known_formats + 1) × statuses`, not
unbounded — a caller cannot explode the time-series count by POSTing
fake extensions.

### Scraping it

`/api/v1/metrics` is **unauthenticated** (the standard Prometheus
pattern). Keep it reachable only from your scraper — never the public
internet. Restrict it at the reverse proxy. Caddy:

```caddyfile
filemorph.example.com {
    @metrics path /api/v1/metrics
    handle @metrics {
        @notprom not remote_ip 10.0.0.0/8 127.0.0.1
        respond @notprom 403
        reverse_proxy 127.0.0.1:8000
    }
    reverse_proxy 127.0.0.1:8000
}
```

Minimal Prometheus scrape config:

```yaml
scrape_configs:
  - job_name: filemorph
    metrics_path: /api/v1/metrics
    scrape_interval: 15s
    static_configs:
      - targets: ["filemorph:8000"]
```

Grafana dashboards and alert rules (uptime, error-rate, p95 latency)
are not bundled in this repo — wire your own against the metric families
above.

---

## Limits on a Community Edition instance

Without `DATABASE_URL` there are no accounts, so by default no caller
gets past the anonymous tier: every request gets 30 MB per file, 1 file
per batch, a 90 MB output cap and 1 concurrent request per client IP
(the [tier table](api-usage-guide.md#tier-quotas--discovery)). That
includes requests with a key from `data/api_keys.json` — the key gets a
request past the API-key check, not onto a bigger tier.

To give your keys a bigger tier, set `API_KEYS_FILE_TIER` to `free`,
`pro`, `business` or `enterprise`, and raise `MAX_UPLOAD_SIZE_MB` with it:

```env
API_KEYS_FILE_TIER=pro
MAX_UPLOAD_SIZE_MB=250
```

Every valid key from the key file then gets that tier's file size, batch
size, output cap and concurrency. A value outside the list stops the
start-up with an error instead of falling back to anonymous; an empty
value means `anonymous`. Pick the smallest tier that covers your
clients' files — the tier decides how much of the server one key can
use:

- **Memory:** single-file results stream from disk, but a batch holds
  every result in RAM until its ZIP is built, and the output cap applies
  per file — so one batch can buffer up to the tier's files per batch ×
  output cap (`pro`: 50 × 400 MB). Give keys only to clients you trust
  with that, and size `MAX_UPLOAD_SIZE_MB` and `MAX_GLOBAL_CONCURRENCY`
  to your RAM (see *Capacity tuning* below).
- **Parallel requests:** `business` (6) and `enterprise` (10) allow more
  parallel requests than the default `MAX_GLOBAL_CONCURRENCY` of 4, so
  one busy key can take every slot, and callers without a key get `503`
  until one frees up.
- **`MAX_UPLOAD_SIZE_MB` (default 100 MB) still caps every whole
  upload request** before any tier limit; a batch is one request.
- **Rate limits don't change:** the per-minute limits count per client
  IP and are the same for every tier.

What the setting leaves alone:

- **Callers without a key stay anonymous** — the web UI included, which
  has no field for a key.
- **Accounts keep their own tier.** With the Cloud Edition database,
  logins and dashboard-minted keys run on their account's tier; the
  setting only covers keys from the key file.
- **Monthly API-call quotas count per account**, so key-file keys are
  never counted — on a Cloud Edition deployment, where accounts are
  metered, leave the setting at `anonymous`. The paid AI `apply` keeps
  requiring an account on an eligible tier.

---

## API Key management

### Generate a new key

```bash
docker compose exec filemorph python scripts/generate_api_key.py
```

### Revoke a key

Keys are stored as SHA-256 hashes in `data/api_keys.json`:

```json
{
  "keys": [
    "abc123hash...",
    "def456hash..."
  ]
}
```

To revoke, delete the corresponding hash entry and save the file.
No restart required — keys are re-read on every request.

### Rotate a key

1. Generate a new key: `python scripts/generate_api_key.py`
2. Update your application/service with the new key
3. Remove the old hash from `data/api_keys.json`

### Cloud Edition — dashboard keys

Signed-in users manage their own keys from the dashboard instead of
the shared file, via `POST /api/v1/keys` (create, rate-limited
10/minute per account), `GET /api/v1/keys` (list) and `DELETE
/api/v1/keys/{key_id}` (revoke, 204). Each account can hold at most
**25 active keys**; `POST /api/v1/keys` past that cap returns `409`
with a message pointing at revoking an unused key first. A key is
shown once, at creation, and stored only as a SHA-256 hash — same
model as the Community Edition file.

Any rejected `X-API-Key` — a wrong dashboard key or a wrong key from the
key file — normally answers `401`. Past **30 failed attempts per minute
per IP** it answers `429` with `Retry-After` instead — a valid key is
never affected by this budget, only guessing is throttled.

---

## AI file operations (commercial add-on)

PII redaction (`POST /api/v1/ai/redact/{detect,apply}`, the `/redact` page) is a
commercial **Enterprise-Edition** add-on under `app/ee/` — **not** part of the
AGPL engine. It is **inert by default**: with `AI_OPERATIONS_ENABLED` unset, the
engine is never imported, `/redact` returns 404, and the API endpoints return
`503` (the endpoints still appear in `/docs` — that's expected; they 503 until
enabled). Configure via three env vars (details + opacity note in `.env.example`):

| Env var | Default | Gates |
|---|---|---|
| `AI_OPERATIONS_ENABLED` | `false` | the whole feature (page, API, engine import) |
| `AI_ELIGIBLE_TIERS` | `pro,business,enterprise` | which paid tiers may run the paid `apply` (free `detect` is open to all) |
| `AI_CREDIT_COST_REDACT` | `1` | credits charged per `apply` (neutral usage unit; no euro price here) |

AI usage is metered in its own credit unit and is **not** counted against the
convert/compress `api_calls` monthly quota. Capability, limits and the GDPR
posture: [`pii-redaction.md`](pii-redaction.md).

---

## Local tools (browser engine)

FileMorph is getting an engine that processes files in the browser instead of
uploading them. It is part of the AGPL engine and ships switched off:
with `LOCAL_TOOLS_ENABLED` unset, every engine URL returns `404`, so does the
device check below, and no page loads the engine. So far it holds the first
modules — reading an image's format, size and orientation from its header,
and compressing a photo to JPEG in the browser — and no tool page uses them
yet.

| Env var | Default | Gates |
|---|---|---|
| `LOCAL_TOOLS_ENABLED` | `false` | serving the engine under `/static/engine/<tree-hash>/`, and the device check at `/device-check` |

### Device check

With the switch on, `/device-check` (also `/de/…` and `/en/…`) measures
whether a phone or computer compresses a large photo in its browser quickly
enough. It makes its own 24- and 48-megapixel test photos, compresses the
24-megapixel one to 2 MB three times, once in a background worker and once
without a target, decodes the 48-megapixel one as a memory test, and shows
each check with its time; **Copy result** gives the whole record as text. A
photo of your own, or one from the camera, can be tried too. The page runs
under the strict CSP profile `local`, so the browser refuses its data
connections and form posts (what `local` does not stop is listed in
[security-overview.md](security-overview.md#content-security-policy)); it
needs no network, and asks for airplane mode before the run. Its state lives
in the address after `#`, which no request carries, so a reload after a
crashed tab still knows what ran, without cookies or local storage (like any
address, it stays in the browser's history); a link with a state the page
could not have written is ignored. **Copy result** holds the model typed in
and the one the browser reports, the browser and system with the user agent,
cores, memory and screen size, the date and time of copying, and each
check's sizes and times — no photo, file name or location. It answers with
`X-Robots-Tag: noindex` and is linked from nowhere.

The engine is plain JavaScript modules in `app/static/engine/`, with no build
step: what the repository holds is what the browser runs. The app serves them
only under `/static/engine/<tree-hash>/…`, as `text/javascript`, cached as
`immutable`; any other hash returns `404`. Every engine response carries the
strict CSP profile `local` (see
[security-overview.md](security-overview.md#content-security-policy)).

`<tree-hash>` is the git tree id of `app/static/engine`, so you can check which
engine a release or commit serves:

```bash
git rev-parse <tag>:app/static/engine
```

Without a clone, the same id from the GitHub API:

```bash
gh api "repos/MrChengLen/FileMorph/contents/app/static?ref=<tag>" --jq '.[] | select(.name=="engine") | .sha'
```

The id in a URL is what the server says it serves. To check the bytes it
actually sends, compare a file's blob id with the tag's:

```bash
curl -s https://<host>/static/engine/<tree-hash>/<file>.js | git hash-object --stdin
git rev-parse <tag>:app/static/engine/<file>.js
```

The engine comes from the site's own origin, so `CORS_ORIGINS` and
`API_BASE_URL` need no change. If your reverse proxy serves `/static/` from
disk itself, pass `/static/engine/` through to FileMorph: the app checks the
hash and sets the type and the CSP.

---

## Operational notes

### Automatic restart

Docker Compose is configured with `restart: unless-stopped` — FileMorph restarts automatically after a server reboot or crash.

Enable your Docker daemon to start on boot:
```bash
sudo systemctl enable docker
```

### Health monitoring

The health endpoint is designed for monitoring tools and load balancers:

```
GET /api/v1/health
```

Example with **uptime monitoring** (e.g. UptimeRobot, Gatus):
- URL: `https://filemorph.example.com/api/v1/health`
- Expected keyword: `"status":"ok"`

Both `/api/v1/health` and `/api/v1/ready` are rate-limited to 30
requests/minute per IP, each counted separately — limits are set per
route by `@limiter.limit(...)` decorators, not globally. A monitor
polling more often than that will start seeing `429` instead of a real
health signal — keep the check interval at 5 seconds or slower (or
poll from more than one source IP).

### Log access

```bash
docker compose logs -f filemorph
```

### Disk space

All file processing happens in temporary directories that are cleaned up automatically after each request. FileMorph does not store uploaded or converted files permanently.

While it runs, a conversion needs space there for the upload, its temporary files and its result. PDF → PDF/A can need several GiB: on Linux, Ghostscript may write up to 2 GiB of temporary files and a result of up to 1 GiB. Up to `MAX_GLOBAL_CONCURRENCY` (default `4`) conversions run at once, so together they can take about 12 GiB plus the uploads and the results still being downloaded.

The only persistent data is `data/api_keys.json`.

### Capacity tuning (NEU-D.1 concurrency limiter)

`/convert`, `/compress`, the PDF tools (`/pdf/*`) and `/ai/redact/*`
enforce a global parallelism cap and a per-actor cap so a single
tenant cannot OOM the worker. The
defaults are sized for a 4 GB host:

| Env var | Default | What it controls |
|---|---|---|
| `MAX_GLOBAL_CONCURRENCY` | `4` | Total parallel conversions across all callers. Past the cap → `503 Service Unavailable` + `Retry-After`. Raise this to roughly the CPU count on a bigger box. |
| `CONCURRENCY_ACQUIRE_TIMEOUT_SECONDS` | `0.5` | How long a request waits for a free slot before giving up. Small values fail fast; raise to absorb longer micro-bursts. |
| `CONCURRENCY_RETRY_AFTER_SECONDS` | `5` | Value sent in the `Retry-After` response header. Should match the typical drain time of a saturated pool. |
| `MEDIA_SUBPROCESS_TIMEOUT_SECONDS` | `85` | Time limit for the audio and video work of one request (video/audio convert + video compress); the files of a batch share it, and a file that runs out of time gets a `400` that names the next step. 85 s keeps the answer within the 100 s a CDN like Cloudflare waits; without one in front, raise it if you regularly convert long or HD footage. Video → GIF stops after 85 s for all its steps, or after this value if it is lower. If you raise it past ten minutes, raise `TEMP_SWEEP_MAX_AGE_MINUTES` (default `10`) above it too: the sweep removes any temp dir older than that, a running request's included. |

Per-actor limits (per user for authenticated callers, per client IP
for everyone else, an IPv6 client per /64 network) are tier-bound and
not env-tunable: anonymous and
free get 1 concurrent request, Pro 3, Business 6, Enterprise 10.
`API_KEYS_FILE_TIER` only picks the tier your key-file keys run on
(on `/ai/redact/*` they stay anonymous); elsewhere, once lifted above
anonymous, their requests count apart from the keyless ones from the
same IP. A
request past the per-actor cap returns `429 Too Many Requests`
with `Retry-After`. These numbers are documented on the public
[`/pricing`](/pricing) page so callers can size their own client
pools to match.

A batch endpoint (`/convert/batch`, `/compress/batch`) holds **one**
concurrency slot for the whole batch — files inside the batch are
processed sequentially. Increasing batch size therefore lengthens
slot-hold time linearly without inflating the parallelism cost.

Processes and threads are capped too: at 4096 for the container
(`pids_limit` in `docker-compose.yml`) and for the systemd service
below (`TasksMax=`). ffmpeg runs a conversion with up to about 20
threads, however many CPU cores the host has (2 per decoder, encoder
and filter graph), so raise this cap only together with
`MAX_GLOBAL_CONCURRENCY`: allow about 200, plus 20 for each parallel
conversion.

### PDF/A-2b conformance (optional ghostscript)

The `pdf → pdfa` conversion target has two paths and falls back
automatically:

- **Markup-only** (always available): pikepdf writes the PDF/A-2b
  markers — XMP `pdfaid:part=2` / `conformance=B`, the `GTS_PDFA1`
  OutputIntent, a fresh `/ID` array, and strips PDF/A-forbidden
  surfaces. Sufficient when the source already has embedded fonts.
- **Ghostscript re-render** (when `gs` is on PATH): runs the source
  through `gs -dPDFA=2` first, which subset-embeds every font and
  drops features PDF/A-2 forbids. Required for sources that
  reference standard-14 fonts without embedding glyph data.

The official Docker image bundles ghostscript so the upgrade path
is on by default. On a custom build or systemd install:

```bash
sudo apt-get install -y ghostscript
```

Without `gs`, `pdf → pdfa` still succeeds — it just produces
markup-only output that veraPDF will reject if the source has
unembedded fonts. The structured log records `mode=rerender` vs
`mode=markup` for each conversion so you can spot the gap. When
Ghostscript fails — with an error, at its 60-second time limit or, on
Linux, at one of its limits on memory (2 GiB of address space), CPU time,
file size (1 GiB per file written) and temporary files (2 GiB together,
10,000 files) — the conversion takes the markup-only path, and the log line
before it says how Ghostscript ended (its exit status, the signal or the
limit that stopped it), not which file it was. A PDF portfolio is the
exception: when Ghostscript fails on it, the user gets a `400`, because the
markup-only path would keep the portfolio's cover alone. The log line then
ends in `portfolio refused`.

Ghostscript can also exit normally with pages or images missing from its
result, as with some damaged PDFs or an image too large for its memory limit.
The conversion then takes the markup-only path too, which works on the
original PDF. The log line before `mode=markup` reads
`ghostscript left content out (<reason>)`: the reason is Ghostscript's own
message, or `pages` when its result has fewer pages than the PDF or can't be
read. If the original has no pages or can't be read either, the user gets a
`400` and the line ends in `the original can't be used`. Ghostscript 9.55
words its messages for a missing image or the rest of a page differently, and
FileMorph doesn't look for them, so use version 10. Ghostscript's result is
used all the same when it has more pages than the PDF shows, as for most PDF
portfolios, where it renders the embedded PDFs.

### JWT secret (Cloud Edition)

With `DATABASE_URL` set, every login is a JWT signed with `JWT_SECRET`.
Whoever knows the secret can sign a valid login token for any account,
so in that mode the app refuses to start unless `JWT_SECRET` is at least
32 characters long and not one of the placeholders published in this
repository. It logs `Refusing to start` with the reason and exits with
status 3, which uvicorn and gunicorn treat as a failed start, so a server
with several workers stops as well. The Community Edition (no
`DATABASE_URL`) issues no logins and does not need the variable.

Generate a secret:

```bash
python -c "import secrets; print(secrets.token_urlsafe(32))"
```

With Docker Compose, put it in `.env` (`.env.example` has the line
commented out):

```env
JWT_SECRET=<the generated value>
```

Everywhere else, hand it to the app in a file rather than on a command
line: `docker run --env-file .env`, or for systemd an `EnvironmentFile=`
outside the app directory, e.g. `/etc/filemorph/filemorph.env`, owned by
root with mode `600`. Don't make the app's own `.env` root-only instead: the
app reads that file itself and would fail to start. A systemd `Environment=`
line can be read by every local user (`systemctl show`). The app reads
`DATABASE_URL` only from the process environment, so it belongs in the same
file.

`docker-compose.cloud.yml` has no fallback for `JWT_SECRET`: without it,
every `docker compose` command that includes the overlay stops with a
message, `down` and `logs` too. The length check cannot tell a random
secret from a guessable one, so always generate it. Changing the secret
signs every user out on their next request, which is also the response to
a suspected leak.

### Auth flows (Cloud Edition)

These endpoints ship in the same codebase but only become useful
when the Cloud Edition is on (Postgres + SMTP configured):

| Endpoint | Purpose | Notes |
|---|---|---|
| `POST /api/v1/auth/register` | Sign up | With SMTP: emails a new address a link to finish signing up (an address with an account: a note to its owner) and answers every address with the same `202`; no account exists until the link is used. Without SMTP: creates the account at once with its address unconfirmed — `201`, `409` for an address with an account, `429` once the address has had its 10 account emails for the day. |
| `POST /api/v1/auth/complete-registration` | Finish sign-up | The token from the emailed link (24-hour TTL) and a password; creates the account with its address confirmed. `400` for a link that is invalid or older than 24 hours, `409` once the address has an account. |
| `POST /api/v1/auth/verify-email` | Mark `users.email_verified_at` | Token bound to email-at-issuance (`eat` claim, 7-day TTL). Email rotation silently invalidates stale links. |
| `POST /api/v1/auth/resend-verification` | New verify link | Auth-required and limited per account (3 a minute, 5 a day) and per address (10 account emails a day, shared with sign-up and password reset). 200 no-op when already verified (`email_verified: true`). 503 when the mail did not go out (no SMTP, delivery failed). The dashboard offers it only when `SMTP_HOST` is set. |
| `DELETE /api/v1/auth/account` | Self-service delete | Last-active-admin guard returns 409; three-field re-confirmation. Limited per IP (1 a minute) and per account (5 an hour). Free / never-paid accounts hard-delete; accounts that have touched Stripe cancel any active subscription first, then keep a restricted record (email, Stripe customer id, tier, created-at only) for the HGB §257 / AO §147 ten-year tax-retention window. Confirmation email sent post-commit. |

All five endpoints write `auth.*` events to the audit-log hash
chain. Outbound email uses the same `SMTP_*` configuration as
password-reset; the FROM address, reply-to, and the body's
"contact us" link are taken from `SMTP_FROM_EMAIL` /
`SMTP_REPLY_TO`. There are no hardcoded operator-domain addresses
in the user-facing copy — self-hosters ship their own support
identity. See [`docs/email-setup.md`](email-setup.md) for the SMTP
walkthrough (provider options, port/TLS choice, sandbox-mode pitfalls,
DSGVO sub-processor disclosure).

### Passkeys

Signed-in users can add passkeys under **Passkeys** in the account menu
and then sign in with a fingerprint, a face or the device's PIN. The
password keeps working. There is no switch: FileMorph offers passkeys as
soon as the instance has accounts and `APP_BASE_URL` is an `https://`
address with a domain name. Browsers make no passkeys for a site without
https or at an IP address, so there FileMorph offers none. A domain with
umlauts or other special characters counts only in its `xn--` form.
`http://localhost`, the default, is for trying passkeys out: they show only
where the page is opened on the server itself.

- **Set `APP_BASE_URL` to the address people open.** Passkeys work only
  there. At any other address of the same instance (a second domain,
  `www.` in front, another port) the sign-in page offers none and the
  account names the right address, so redirect the others to this one.
- **A new domain makes the existing passkeys useless.** Each belongs to
  the domain it was made for, and nothing can move it. After such a change
  users sign in with their password and add new ones; the old ones can be
  removed in the account.
- **A lost device locks nobody out.** The password still signs in. A
  password reset removes all passkeys of the account and ends every
  session, which is also what to do when a device is gone: removing its
  passkey alone does not sign it out. The password managers keep their
  copies, which no longer work; the reset page and its email ask the user
  to delete them there.
- **Without SMTP** nobody can reset a password, so the account page asks
  the user to remove the lost device's passkey and to turn to you.
  [Changing `JWT_SECRET`](#jwt-secret-cloud-edition) signs the device
  out, and everyone else with it; otherwise its session runs out 30 days
  after the sign-in. Adding a passkey works the same, but the owner gets
  no email about it.

What is stored and checked is in
[`security-overview.md` § Passkeys](security-overview.md#passkeys-cloud-edition),
the endpoints are in the [API reference](api-reference.md#endpoints).

### Promoting an admin

Phase 1 has no cockpit UI for promoting the first admin — registration
always creates a regular user. Run this on the server (or `docker
compose exec`) after registering the account that should have access
to `/cockpit`:

```bash
docker compose exec filemorph python scripts/promote_admin.py you@example.com
```

It looks the user up by email, whatever the case of the letters A–Z,
and sets `role=admin`; its output names the address as registered.
Running it again on an already-promoted address is a no-op. A deleted
account kept for the tax records is never promoted; if the address was
registered again, the new account is. This is also the recovery path if the last
admin was demoted — there is no other way back into the cockpit. It
only sets the role: it does not reactivate a deactivated account.
Requires `DATABASE_URL` (Cloud Edition).

### Updating

```bash
git pull
docker compose build --no-cache
docker compose up -d
```

API keys in `./data/` are preserved across updates.

The container applies new database migrations when it starts. Since
migration `016_email_case_insensitive`, an email address is unique among
live accounts whatever the case of its letters A–Z. If two live accounts
have addresses that differ only in upper and lower case
(`Anna@example.com`, `anna@example.com`), that migration stops before it
changes anything and the container does not start; its log gives the
number of such addresses, never the addresses. To list them, run in the database:

```sql
SELECT lower(email COLLATE "C") AS address, count(*) AS accounts
FROM users WHERE deleted_at IS NULL
GROUP BY lower(email COLLATE "C") HAVING count(*) > 1;
```

Start the release you ran before again (the database is as it was), ask
the account holders which account to keep, and have them delete the other
in the dashboard. An account deactivated in the cockpit still counts and
cannot sign in to do so: reactivate it there first. A deleted account
kept for the tax records does not count. Then update again.

---

## systemd service (without Docker)

For running FileMorph directly as a Linux service, behind the same
reverse proxy used above (Caddy/nginx on `127.0.0.1:8000` — see
"Reverse proxy (HTTPS)"):

```ini
# /etc/systemd/system/filemorph.service

[Unit]
Description=FileMorph file conversion service
After=network.target

[Service]
Type=simple
User=filemorph
WorkingDirectory=/opt/filemorph
Environment="PATH=/opt/filemorph/.venv/bin:/usr/bin"
# Variables the app reads only from the process environment (DATABASE_URL,
# FORWARDED_ALLOW_IPS, FILEMORPH_IMAGE_MAX_MEGAPIXELS) and, for the Cloud
# Edition, JWT_SECRET: in a root-owned file, mode 600 (see "JWT secret
# (Cloud Edition)" above), never in an Environment= line.
EnvironmentFile=-/etc/filemorph/filemorph.env
ExecStart=/opt/filemorph/.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
Restart=on-failure
RestartSec=5
# Hardening: docker-compose.yml's limits, plus a /tmp of its own and a
# read-only file system.
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
TasksMax=4096
LimitCORE=0

[Install]
WantedBy=multi-user.target
```

The leading `-` in `EnvironmentFile=-` makes the file optional, so the
service also starts on a Community Edition install that has none.

The hardening lines keep the service from gaining privileges through
setuid programs (`NoNewPrivileges=`), give it a `/tmp` of its own for
its temporary folders (`PrivateTmp=`), and make the whole file system
read-only for it (`ProtectSystem=strict`): while it runs, FileMorph
writes nothing but those temporary folders. The scripts that write
`data/api_keys.json` (see "API Key management") run from your shell,
outside the service. `TasksMax=` caps its processes and threads, so a
fork past the cap fails instead of filling the host's process table
(see "Capacity tuning" above), and `LimitCORE=0` turns off core dumps,
which would write uploaded data from memory to disk.

Three things this unit gets right that a naive copy of the Docker
setup would miss:

- **`PATH` includes `/usr/bin`.** The venv's `bin/` only holds Python
  entry points; `ffmpeg`, `gs` (Ghostscript) and `soffice`
  (`filemorph:office`-equivalent installs) are system binaries under
  `/usr/bin`. Without it on `PATH`, uvicorn starts fine but video/audio
  conversion and the Ghostscript PDF/A re-render path silently fall back
  or fail.
- **`EnvironmentFile=` puts these variables into the process environment.**
  `DATABASE_URL`, `FORWARDED_ALLOW_IPS` and
  `FILEMORPH_IMAGE_MAX_MEGAPIXELS` are read directly from the process
  environment (`os.environ`), not through the application's own
  `.env` parsing (that only covers the settings pydantic-settings
  declares). Under Docker, `env_file:` in `docker-compose.yml` does
  this for you; under systemd nothing does unless you add
  `EnvironmentFile=` yourself — without it, a `.env` sitting in
  `WorkingDirectory` is silently ignored for these three variables. Put
  them in the same root-owned file as `JWT_SECRET`.
- **Bind `127.0.0.1`, not `0.0.0.0`.** Consistent with the reverse-proxy
  guidance above: the proxy is the only thing that should be reachable
  from outside, and binding the app to loopback makes that true at the
  socket level instead of relying on a firewall rule.

**Run one process** (the unit above has no `--workers` flag, which
defaults to 1). The rate limiter and the `/convert` + `/compress`
concurrency caps (`MAX_GLOBAL_CONCURRENCY` and friends, see "Capacity
tuning" above) are in-memory and per-process, so every additional
process gets its own set — `--workers N` and `N` separate `.service`
instances behind the proxy alike silently multiply those limits by `N`.

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now filemorph
sudo systemctl status filemorph
```

---

## Security checklist

- [ ] Set `CORS_ORIGINS` to your specific domain(s), not `*`
- [ ] Set `APP_DEBUG=false` in production (with `true`, error texts — which can quote uploaded files — go into the log)
- [ ] Cloud Edition: set `JWT_SECRET` to a generated value of at least 32 characters (see [JWT secret](#jwt-secret-cloud-edition))
- [ ] Keep `data/api_keys.json` out of version control (it is in `.gitignore`)
- [ ] Use HTTPS (see Caddy or nginx above)
- [ ] Cloud Edition: set `APP_BASE_URL` to the address people open; [passkeys](#passkeys) and the links in emails depend on it
- [ ] Bind the published port to loopback (`ports: ["127.0.0.1:8000:8000"]`) once a reverse proxy is in front of it
- [ ] Set `FORWARDED_ALLOW_IPS` to your proxy's actual address, never `*` (see "HSTS behind Docker" above)
- [ ] Set `MAX_UPLOAD_SIZE_MB` to a sensible limit for your use case
- [ ] Restrict network access if the service is internal-only
- [ ] Restrict `/api/v1/metrics` at the reverse proxy — it is unauthenticated while `METRICS_ENABLED` is on, which is the default (see [Monitoring & metrics](#monitoring--metrics))
- [ ] Rotate API keys regularly
- [ ] Cloud Edition: set a strong `POSTGRES_PASSWORD` (the overlay falls back to `changeme`)
- [ ] Cloud Edition: run the app without the database superuser (see [Without the database superuser](#without-the-database-superuser))
- [ ] Monitor disk usage (temp files are cleaned up, but check `/tmp` if issues occur)
