# SPDX-License-Identifier: AGPL-3.0-or-later
import json
import os
from pathlib import Path

# Must be set before app modules are imported so slowapi reads it at Limiter init time.
os.environ["RATELIMIT_ENABLED"] = "0"

# Under pytest-xdist every worker gets a temp directory of its own, so that the
# tests that compare the `fm_*` directories before and after a request never see
# another worker's. TMPDIR carries it into the subprocesses the tests start.
# mkdtemp makes it fresh and private (0700) on every run, where a fixed name
# could be taken over by another user of a shared machine.
if os.environ.get("PYTEST_XDIST_WORKER"):
    import atexit
    import shutil
    import tempfile

    _worker_tmp = tempfile.mkdtemp(prefix=f"filemorph-tests-{os.environ['PYTEST_XDIST_WORKER']}-")
    atexit.register(shutil.rmtree, _worker_tmp, ignore_errors=True)
    os.environ["TMPDIR"] = _worker_tmp
    tempfile.tempdir = _worker_tmp

# Cloud-Edition tests (accounts, billing, audit, quotas, cockpit) opt into the
# shared in-memory SQLite database of tests/support/db.py (`cloud_db`). By
# default, `DATABASE_URL` stays unset so the Community-Edition tests run
# exactly as before.

import pytest
from fastapi.testclient import TestClient

from app.core import security as sec_module
from app.main import app

# The browser tests need browsers and run in .github/workflows/browser.yml,
# with tests/browser/pytest.ini as their own rootdir; this suite has none.
collect_ignore = ["browser"]

TEST_KEY = "test-api-key-filemorph-ci"


@pytest.fixture(scope="session", autouse=True)
def setup_test_api_key(tmp_path_factory):
    """Create a temporary api_keys.json with a known test key."""
    tmp = tmp_path_factory.mktemp("data")
    keys_file = tmp / "api_keys.json"
    import hashlib

    key_hash = hashlib.sha256(TEST_KEY.encode()).hexdigest()
    keys_file.write_text(json.dumps({"keys": [key_hash]}))

    original = sec_module.settings.api_keys_file
    sec_module.settings.__dict__["api_keys_file"] = str(keys_file)
    yield
    sec_module.settings.__dict__["api_keys_file"] = original


@pytest.fixture(scope="session")
def client():
    """Opens the pages on the server itself, where they offer passkeys, but by
    another name than ``APP_BASE_URL``: a link built from the request's host
    instead of the setting shows."""
    with TestClient(app, base_url="http://127.0.0.1:8000") as c:
        yield c


@pytest.fixture
def auth_headers():
    return {"X-API-Key": TEST_KEY}


@pytest.fixture
def accounts_on(monkeypatch):
    """Run as an instance with user accounts (Cloud Edition): a session factory
    exists, so the limit messages offer anonymous callers a free account, the
    account pages render and the navigation links Sign In. No database stands
    behind it — ``get_db`` opens a session that nothing queries, which holds
    only for requests without credentials (no ``X-API-Key``, no
    ``Authorization``): anonymous ones."""
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from app.db import base as db_base

    monkeypatch.setattr(db_base, "AsyncSessionLocal", async_sessionmaker())


@pytest.fixture
def email_on(monkeypatch):
    """A server that can send mail (``SMTP_HOST`` set). Pages and routes both
    ask ``smtp_configured()``, so this one setting switches them together."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "smtp_host", "smtp.example.test")


@pytest.fixture(params=[False, True], ids=["community", "accounts"])
def accounts(request):
    """Run a test on both editions: without a database (the suite's default, no
    accounts) and with accounts (``accounts_on``). The value says which."""
    if request.param:
        request.getfixturevalue("accounts_on")
    return request.param


@pytest.fixture
def in_process_child(monkeypatch):
    """Run the child steps of ``app/converters/_isolated.py`` in the test
    process, so what a test patches here (a lower page cap, say) reaches the
    step. The parent's side stays as it is — the one JSON line the child
    prints, the errors ``run_isolated`` makes of it; only the process and its
    limits are gone."""
    import subprocess

    from app.converters import _isolated

    real_spawn = _isolated.spawn

    def spawn(args, *, timeout, tmp_dir):
        if args[0] != _isolated.__name__:  # another child, e.g. PDF → TXT's
            return real_spawn(args, timeout=timeout, tmp_dir=tmp_dir)
        outcome = json.dumps(_isolated._main(args[1:]))
        return subprocess.CompletedProcess(args, 0, outcome + "\n", None)

    monkeypatch.setattr(_isolated, "limit_resources", lambda *limits: None)
    monkeypatch.setattr(_isolated, "spawn", spawn)


@pytest.fixture
def sample_jpg(tmp_path) -> Path:
    from PIL import Image

    img = Image.new("RGB", (100, 100), color=(200, 100, 50))
    path = tmp_path / "sample.jpg"
    img.save(str(path), format="JPEG")
    return path


@pytest.fixture
def sample_png(tmp_path) -> Path:
    from PIL import Image

    img = Image.new("RGBA", (50, 50), color=(0, 128, 255, 200))
    path = tmp_path / "sample.png"
    img.save(str(path), format="PNG")
    return path


@pytest.fixture
def sample_txt(tmp_path) -> Path:
    path = tmp_path / "sample.txt"
    path.write_text("Hello FileMorph!\nLine two.\nLine three.")
    return path


@pytest.fixture
def redact_enabled():
    """Flip the AI-redaction gate on BOTH surfaces that read it: ``settings``
    (route-level 404 gate, read per request) and the Jinja global (template
    ``{% if %}``, set once at import). Shared by the redact-page, footer and
    homepage test modules — keep the two flips together or pages and their
    discovery surfaces disagree."""
    from app.core.config import settings
    from app.core.templates import templates

    s = settings.__dict__
    saved_s = {k: s.get(k) for k in ("ai_operations_enabled", "ai_eligible_tiers")}
    s.update(ai_operations_enabled=True, ai_eligible_tiers="pro,business,enterprise")
    g = templates.env.globals
    saved_g = {k: g.get(k) for k in ("ai_operations_enabled", "ai_eligible_tiers")}
    g["ai_operations_enabled"] = True
    g["ai_eligible_tiers"] = ["pro", "business", "enterprise"]
    yield
    s.update(saved_s)
    g.update(saved_g)


OPERATOR_PAGES = Path(__file__).parent / "support" / "operator_pages"


@pytest.fixture
def operator_pages(monkeypatch):
    """Give the instance an imprint, privacy policy and terms of use, as
    OPERATOR_PAGES_DIR does: stand-in texts in both languages
    (tests/support/operator_pages/). Without them the three pages 404 and
    nothing links to them. One surface: routes and templates both read the
    setting per request."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "operator_pages_dir", str(OPERATOR_PAGES))


@pytest.fixture
def every_page_on(monkeypatch, redact_enabled, accounts_on, operator_pages):
    """Open every gated page as well: /pricing, /enterprise, /cancel, /redact,
    /device-check, the account pages (/login, /dashboard …, via
    ``accounts_on``) and the legal pages (``operator_pages``). Same two
    surfaces as ``redact_enabled``: ``settings`` for the route's 404 gate,
    the Jinja globals for the template."""
    from app.core.config import settings
    from app.core.templates import templates

    monkeypatch.setattr(settings, "local_tools_enabled", True)
    monkeypatch.setattr(settings, "pricing_page_enabled", True)
    monkeypatch.setitem(templates.env.globals, "pricing_enabled", True)
    monkeypatch.setattr(settings, "stripe_secret_key", "configured-for-this-test")
    monkeypatch.setitem(templates.env.globals, "stripe_enabled", True)
