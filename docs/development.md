# Development Guide

This guide covers the project architecture, how to run tests, add new converters, and contribute code.

---

## Project structure

```
filemorph/
├── app/
│   ├── main.py                  # FastAPI app: middleware, routers, UI route
│   ├── compat.py                # Frozen (.exe) vs. source detection + path helpers
│   ├── api/
│   │   ├── deps.py              # API-Key authentication dependency
│   │   └── routes/
│   │       ├── convert.py       # POST /api/v1/convert
│   │       ├── compress.py      # POST /api/v1/compress
│   │       ├── formats.py       # GET  /api/v1/formats
│   │       ├── health.py        # GET  /api/v1/health, /ready
│   │       ├── auth.py          # Cloud Edition: register / login / account
│   │       ├── keys.py          # Cloud Edition: dashboard API-key CRUD
│   │       ├── billing.py       # Cloud Edition: Stripe checkout + webhook
│   │       └── cockpit.py       # Cloud Edition: admin routes
│   ├── core/
│   │   ├── config.py            # Settings loaded from .env via pydantic-settings
│   │   ├── security.py          # API key generation, hashing, validation
│   │   ├── rate_limit.py        # slowapi limiter + failed-key budget
│   │   ├── quotas.py            # Per-tier size / concurrency / output caps
│   │   └── audit.py             # Tamper-evident audit-log hash chain
│   ├── converters/
│   │   ├── base.py              # BaseConverter base class
│   │   ├── registry.py          # Converter registry (@register decorator)
│   │   ├── image.py             # Image conversions (Pillow + pillow-heif + pillow-avif-plugin)
│   │   ├── document.py          # Document conversions (docx, pdf, txt, md)
│   │   ├── video.py             # Video conversions (ffmpeg-python)
│   │   ├── audio.py             # Audio conversions (ffmpeg-python)
│   │   └── spreadsheet.py       # Spreadsheet conversions (openpyxl, csv, json)
│   ├── compressors/
│   │   ├── image.py             # Image quality / target-size compression (Pillow)
│   │   ├── video.py             # Video CRF compression (ffmpeg)
│   │   └── pdf.py               # PDF compression
│   ├── db/                      # SQLAlchemy models + async engine (Cloud Edition)
│   ├── ee/                      # Commercial-licensed add-ons (PII redaction) — inert by default
│   ├── models/
│   │   └── schemas.py           # Pydantic response schemas
│   ├── static/                  # CSS, JavaScript and vendored assets (Chart.js, Swagger UI)
│   └── templates/               # Jinja2 HTML templates
├── alembic/                     # Cloud Edition schema migrations
├── tests/
├── scripts/
│   ├── generate_api_key.py      # CLI key generator
│   ├── promote_admin.py         # Promote a registered user to the admin role
│   ├── first_run.py             # Called by Docker entrypoint on first start
│   └── build-tailwind.sh        # Rebuilds the self-hosted Tailwind bundle
├── data/
│   └── api_keys.json            # Hashed API keys (gitignored)
├── run.py                       # Entry point for direct Python runs
├── dev.ps1                      # Windows developer startup script (auto-setup + server)
├── create-shortcut.ps1          # Creates a Desktop shortcut for dev.ps1
├── start.bat                    # Windows launcher: Docker mode
├── start.sh                     # Linux/macOS launcher: Docker mode
├── entrypoint.sh                # Docker container entrypoint (first-run key setup)
├── docker-compose.yml           # Community Edition (default)
├── docker-compose.cloud.yml     # Cloud Edition overlay (Postgres, JWT, billing)
├── docker-compose.office.yml    # High-fidelity docx→pdf overlay (LibreOffice)
├── requirements.txt             # Direct dependencies (source of truth for versions)
└── requirements.lock            # Hash-pinned lockfile — what the image actually installs
```

---

## Development setup

### Windows (recommended — one command)

```powershell
git clone https://github.com/MrChengLen/FileMorph.git
cd FileMorph
.\dev.ps1
```

`dev.ps1` creates the virtual environment, installs dependencies, generates an API key on
first run, and starts uvicorn with `--reload`. Code changes are picked up automatically
without restarting the server.

`dev.ps1` installs only `requirements.txt` (the runtime dependencies). To run
tests or lint locally, also install the dev tools it doesn't cover
(`pytest`, `ruff`, `pip-audit`, …):

```powershell
.venv\Scripts\pip.exe install -r requirements-dev.txt
```

### Linux / macOS

```bash
git clone https://github.com/MrChengLen/FileMorph.git
cd FileMorph

python3 -m venv .venv   # Python 3.11 or newer
source .venv/bin/activate

pip install -r requirements-dev.txt
cp .env.example .env
python scripts/generate_api_key.py

uvicorn app.main:app --reload
```

### Live reload

With `--reload`, uvicorn watches the project directory for file changes and
restarts the server process automatically. No manual restart needed when editing Python files.

The local engine (`app/static/engine/`, served only with `LOCAL_TOOLS_ENABLED=true`)
is the exception: `--reload` watches `*.py` files only, and the server computes the
engine's URL hash once per process. After editing an engine file, restart the server
by hand — otherwise the browser keeps the old file, which it caches for good under
the old hash.

---

## Running tests

```bash
pytest tests/ -v
```

Run a single test file:
```bash
pytest tests/test_convert_image.py -v
```

Run with coverage (optional — `pytest-cov` isn't in `requirements-dev.txt`,
install it separately: `pip install pytest-cov`):
```bash
pytest tests/ --cov=app --cov-report=term-missing
```

### Browser tests

`tests/browser/` checks in real browsers what the suite above can only check as
headers: that a page under the `local` CSP profile opens no data connection and
posts no form — no fetch, XHR, beacon, WebSocket, EventSource or form post
reaches the server — while the same probes on a `default` page do. Navigation,
pop-up windows, workers started from outside the engine, WebRTC and requests for
images and scripts from the same origin are outside what the profile blocks
(`app/core/csp.py`). They also upload files with names beyond ASCII and check
the name a page gives the download, and they check the navigation bar: it stays
on screen while the page scrolls, its menu and language choice open and close
by tap and by keyboard, and nothing lies over the open menu. For passkeys, a
stand-in answers for the device and for the API: the tests sign in with one and
add, rename and remove it in the account. Each test runs in Chromium and in
WebKit (Safari's engine). They need browsers, so `pytest tests/`
leaves them out; the `Browser tests` workflow (`.github/workflows/browser.yml`)
runs them on every pull request, in the Playwright image of the release
`requirements-browser.txt` pins.

To run them on your machine, install Playwright from its lockfile and let it fetch
its browsers once:
```bash
pip install --require-hashes -r requirements-browser.lock
python -m playwright install chromium webkit
python -m pytest -c tests/browser/pytest.ini tests/browser
```
`-c tests/browser/pytest.ini` makes `tests/browser/` the rootdir, so the suite's
`tests/conftest.py` is not loaded. On Windows, pip asks for `colorama` as well
(pytest needs it there, the Linux lockfile does not list it): add `--no-deps` and
keep the development environment's own copy.

---

## Linting and formatting

FileMorph uses [ruff](https://docs.astral.sh/ruff/) for both linting and formatting.

```bash
# Check for issues
ruff check .

# Auto-fix fixable issues
ruff check --fix .

# Format code
ruff format .
```

CI will fail if either check fails — run both before pushing.

---

## How the converter registry works

The registry maps `(source_format, target_format)` pairs to converter classes.
Converters register themselves using the `@register` decorator:

```python
# app/converters/registry.py
from app.converters.registry import register
from app.converters.base import BaseConverter


@register(("txt", "pdf"))
class TxtToPdfConverter(BaseConverter):
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        # ... conversion logic ...
        return output_path
```

The `register` decorator accepts one or more `(src, tgt)` tuples:

```python
@register(("heic", "jpg"), ("heif", "jpg"))
class HeicToJpgConverter(BaseConverter): ...
```

The `_ensure_loaded()` function in `registry.py` imports all converter modules at startup
so their `@register` decorators run. Add new modules to `_ensure_loaded()` when creating
a new converter file.

> **Note:** the AI / PII-redaction feature under `app/ee/` is **not** a registry
> converter. It is commercial-licensed (`LicenseRef-FileMorph-Commercial`), lives
> outside the `@register` plugin model, is lazy-imported only by the gated
> `app/api/routes/ai.py`, and is inert unless `AI_OPERATIONS_ENABLED` is set —
> don't try to `@register` a redaction "format". See `docs/pii-redaction.md`.

---

## Adding a new converter

### Step 1 — Create or open the relevant converter file

Choose the appropriate file based on the category:
- `app/converters/image.py` — images
- `app/converters/document.py` — documents
- `app/converters/video.py` — video
- `app/converters/audio.py` — audio
- `app/converters/spreadsheet.py` — data files

For a completely new category, create a new file.

### Step 2 — Implement the converter

```python
# Example: adding EPUB → TXT support in a new app/converters/ebook.py

from pathlib import Path
from app.converters.base import BaseConverter
from app.converters.registry import register


@register(("epub", "txt"))
class EpubToTxtConverter(BaseConverter):
    def convert(self, input_path: Path, output_path: Path, **kwargs) -> Path:
        import ebooklib
        from ebooklib import epub
        from bs4 import BeautifulSoup

        book = epub.read_epub(str(input_path))
        texts = []
        for item in book.get_items_of_type(ebooklib.ITEM_DOCUMENT):
            soup = BeautifulSoup(item.get_content(), "html.parser")
            texts.append(soup.get_text())

        output_path.write_text("\n\n".join(texts), encoding="utf-8")
        return output_path
```

### Step 3 — Register the module in `_ensure_loaded()`

Open `app/converters/registry.py` and add the import:

```python
def _ensure_loaded() -> None:
    global _loaded
    if _loaded:
        return
    _loaded = True
    import app.converters.audio  # noqa: F401
    import app.converters.document  # noqa: F401
    import app.converters.ebook  # noqa: F401  ← add this
    import app.converters.image  # noqa: F401
    import app.converters.spreadsheet  # noqa: F401
    import app.converters.video  # noqa: F401
```

### Step 4 — Add dependencies

Add any new Python packages to `requirements.txt`, then recompile `requirements.lock` — the image installs only from the lockfile, and CI's `lockfile-drift` job fails until the two match (command under "Reproducible builds" in [`self-hosting.md`](self-hosting.md)). Add system-level dependencies to `Dockerfile`.

### Step 5 — Write tests

```python
# tests/test_convert_ebook.py


def test_epub_to_txt(client, auth_headers, tmp_path):
    # Create a minimal EPUB for testing
    epub_path = tmp_path / "sample.epub"
    # ... create test epub ...

    with epub_path.open("rb") as f:
        res = client.post(
            "/api/v1/convert",
            headers=auth_headers,
            files={"file": ("sample.epub", f, "application/epub+zip")},
            data={"target_format": "txt"},
        )
    assert res.status_code == 200
    assert len(res.content) > 0
```

### Step 6 — Update the format lists

Formats are also listed by hand in several places — [docs/formats.md](formats.md) is one —
and tests compare them with the registry, so the build fails until they agree. The full
list, with the test that pins each place, is under "Parity places" below.

---

## Adding a new compressor

Compressors live in `app/compressors/`. Each compressor is a plain function (not a class):

```python
# app/compressors/image.py (existing)


def compress_image(input_path: Path, output_path: Path, quality: int = 85) -> Path: ...
```

Add the new format to the `_SUPPORTED_FORMATS` list in the relevant compressor file,
and import + call it from `app/api/routes/compress.py`.

**Parity places to update in the same PR**, for either a new converter or a new
compressor format — each is pinned by a test, so a missed one fails the build:

- `docs/formats.md` (the From → To tables and the Audio/Video lists), the README
  (the drop-zone mockup and the "Supported Formats" table), the homepage FAQ
  answer "Which file formats can I convert?" (EN + DE), the "FileMorph converts …"
  sentence in `/llms.txt`, and the "Convert …" entries of the JSON-LD `featureList`
  (`app/core/jsonld.py`) — `tests/test_format_lists_match_registry.py` compares
  each with the registry.
- The homepage drop-zone captions `#supported-convert` and `#supported-compress`
  (`app/templates/partials/convert_tool.html`, EN + DE) —
  `tests/test_homepage_drop_zone_modes.py` compares them with `/api/v1/formats`.
- `_FORMAT_CATEGORY` in `app/api/routes/pages.py` — `tests/test_formats_categories.py`
  fails for a source format without a category (it would land in the "Other"
  bucket on `/formats`).
- If the registry gets a second spelling of a format (as `jpeg` is of `jpg`):
  `SPELLINGS` in `app/core/convert_pairs.py` **and** `_SAME` in
  `tests/test_format_search.py`. Otherwise `/formats` lists the spelling as a
  format of its own, with a "conversion" into its twin. A new tool page
  (`kind="tool"` in `app/core/catalog.py`) needs its formats in `_tool_formats()`
  (`app/api/routes/pages.py`), or the format search can't find it; that test
  fails until it has them.
- If the format supports target-size compression, `TARGET_SIZE_FORMATS` in
  `app/compressors/image.py` **and** the matching `TARGET_SIZE_FORMATS` array
  in `app/static/js/app.js` — `tests/test_target_size_formats_parity.py`
  fails the build if the two disagree, and also pins the hand-written claims about
  which formats take a target size (homepage FAQ, `/formats`, `/llms.txt`, the
  OpenAPI form-field docs, the `/tools` card); the `/compress` page copy is pinned
  by `tests/test_compress_page.py`.
- If the format is a video Compress takes, `_SUPPORTED_FORMATS` in
  `app/compressors/video.py` **and** `COMPRESS_VIDEO_TYPES` in
  `app/static/js/app.js` — `tests/test_convert_without_quality.py` fails the
  build if the two disagree.
- A test per new format/pair (Step 5 above / the equivalent for compressors).

---

## API key internals

Key lifecycle:
1. `secrets.token_urlsafe(32)` generates a 256-bit random key
2. `hashlib.sha256(key.encode()).hexdigest()` produces the stored hash
3. On each request, the submitted key is hashed and compared against stored hashes
4. Plaintext keys never touch disk

All logic is in `app/core/security.py`.

---

## Environment variables reference

Defined in `app/core/config.py` using pydantic-settings — a representative
slice (the real class has ~40 fields: JWT, Stripe, SMTP, audit-log,
concurrency, AI-redaction and office-engine settings besides these):

```python
class Settings(BaseSettings):
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    app_debug: bool = False
    app_version: str = "1.5.0"
    api_keys_file: str = ""  # resolved to data/api_keys.json if left empty
    max_upload_size_mb: int = 100
    cors_origins: str = "http://localhost:8000"
```

All settings can be overridden via environment variables or `.env`
(uppercase, same names). [`.env.example`](../.env.example) is the
source of truth for the full list — every variable there carries a
one-line description; this section only shows the shape.

---

## Making a release

`main` is branch-protected, so the version bump goes through a PR; the
**signed** tag is cut afterwards on the merged commit. Release tags must be
GPG-signed — `.github/workflows/release.yml` rejects unsigned tags (fail-closed),
and only keys listed in [`release-signing.md`](release-signing.md) verify.

1. On a branch, bump the version in `pyproject.toml` and `app/core/config.py`
   (e.g. `1.1.0.dev0` → `1.1.0`), and run
   `python scripts/changelog.py --release X.Y.Z`. It folds every entry from
   `changelog.d/` into `CHANGELOG.md` and puts them, together with everything
   already in `[Unreleased]`, under a new `## [X.Y.Z] — <date>`.
2. Open a PR, let CI go green, and merge it to `main`.
3. Check that `changelog.d/` on `main` holds only `README.md`. If a PR merged
   in between, its entry belongs to this release too: run
   `python scripts/changelog.py --release X.Y.Z` again in a follow-up PR (the
   late entry joins the heading already cut), merge it, and tag that commit.
4. Cut the **signed** tag on the merged commit. On Windows do this in **Git Bash**
   (the GPG agent isn't reachable from PowerShell):
   ```bash
   git checkout main && git pull origin main
   git tag -s vX.Y.Z -m "release vX.Y.Z"   # prompts for the GPG passphrase
   git verify-tag vX.Y.Z                     # must print "Good signature"
   git push origin vX.Y.Z
   ```

The tag push triggers `release.yml` (verifies the signature, publishes the
GitHub Release with a source tarball, the CycloneDX SBOM and
`IMAGE_DIGEST.txt`) and `docker.yml` (builds + cosign-signs the slim and
office images to GHCR). See [`release-signing.md`](release-signing.md)
for key setup/rotation and `docs/patch-policy.md` for the versioning rules.
