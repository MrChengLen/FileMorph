# SPDX-License-Identifier: AGPL-3.0-or-later
"""The operator's legal pages: imprint, privacy policy and terms of use.

FileMorph ships no legal text: whoever runs an instance puts their own in
the folder ``OPERATOR_PAGES_DIR`` names, one HTML fragment per page and
language (app/core/operator_pages.py, docs/self-hosting.md, "Add your legal pages").

Guards:
  - Without a text a page does not exist: its routes answer 404, and no
    page, form, sitemap or llms.txt links it. The sentences that carried the
    link still read as sentences.
  - With one, the page shows it under FileMorph's heading, unchanged and
    never evaluated as a template; its opening <p><small> line goes under
    the heading. A text in one language serves both, marked with its own
    ``lang``. An edited file shows on the next request, and so does one
    whose permissions were fixed.
  - A file that can't serve as a page (empty, too large, not UTF-8) is
    skipped with a warning, anything but a regular file without opening it,
    and a link is followed only to a file in the folder; the start-up log
    says which pages the instance serves, or why it serves none, and never
    stops the start.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import time

import pytest
from bs4 import BeautifulSoup

from app.core import operator_pages
from app.core.config import settings
from app.core.operator_pages import MAX_BYTES
from tests.support.sitemap import sitemap_bodies

_LEGAL_URLS = [
    f"{prefix}/{page}"
    for prefix in ("", "/de", "/en")
    for page in ("impressum", "imprint", "privacy", "terms")
]
_LEGAL_HREF = re.compile(r'href="[^"]*/(?:impressum|imprint|privacy|terms)\b')
_PAGE = "<section><h2>1. Scope</h2><p>Sample text.</p></section>\n"


@pytest.fixture
def pages_dir(tmp_path, monkeypatch):
    """An empty OPERATOR_PAGES_DIR; each test writes the files it needs."""
    monkeypatch.setattr(settings, "operator_pages_dir", str(tmp_path))
    return tmp_path


def _write(folder, name: str, content: str | bytes) -> None:
    path = folder / name
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8", newline="\n")
    else:
        path.write_bytes(content)


def _soup(client, url: str) -> BeautifulSoup:
    r = client.get(url)
    assert r.status_code == 200, f"{url} -> {r.status_code}"
    return BeautifulSoup(r.text, "html.parser")


# ── Without texts: no page and no link ───────────────────────────────────────


def test_without_a_folder_the_legal_pages_do_not_exist(client, monkeypatch):
    monkeypatch.setattr(settings, "operator_pages_dir", "")
    for url in _LEGAL_URLS:
        r = client.get(url)
        assert r.status_code == 404, url
        assert re.search(r"<title>[^<]*404", r.text), f"{url}: not the 404 page"


def test_without_texts_nothing_links_a_legal_page(client, every_page_on, monkeypatch):
    """Every other page and switch on (hosting sentence, sign-up form, the
    cancellation form, the cookie notice), but no texts in the folder."""
    monkeypatch.setattr(settings, "operator_pages_dir", "")
    for url in ("/en/", "/de/", "/en/pricing", "/en/register", "/en/contact", "/en/cancel"):
        r = client.get(url)
        assert r.status_code == 200, url
        assert not _LEGAL_HREF.findall(r.text), f"{url} links {_LEGAL_HREF.findall(r.text)}"
    for url, body in {**sitemap_bodies(client), "/llms.txt": client.get("/llms.txt").text}.items():
        assert not re.search(r"/(?:impressum|imprint|privacy|terms)\b", body), url


def test_without_texts_the_sentences_still_read(client, every_page_on, monkeypatch):
    monkeypatch.setattr(settings, "operator_pages_dir", "")
    home = _soup(client, "/en/")
    # The hosting sentence ends where its link stood.
    assert "connections via Cloudflare (USA)." in " ".join(home.get_text().split())
    assert "privacy policy § 4" not in home.get_text()
    # No terms hint under the start button; the cookie notice without "Details".
    assert not home.select('[data-component="terms-hint"]')
    notice = home.find(id="cookie-notice")
    assert notice is not None and "Details" not in notice.get_text()
    assert (
        "Server at Hetzner in Germany, connections via Cloudflare (USA)."
        in client.get("/llms.txt").text
    )
    # The sign-up form names neither page, the contact form no privacy policy.
    register = _soup(client, "/en/register")
    assert "By creating an account" not in register.get_text()
    assert "How we process your data" not in register.get_text()
    contact = _soup(client, "/en/contact")
    assert "How we process your data" not in contact.find(id="contact-form").get_text()
    cancel = _soup(client, "/en/cancel")
    assert "We use these details only" not in cancel.find(id="cancel-form").get_text()


def test_start_up_log_says_there_are_no_legal_pages(monkeypatch, caplog):
    monkeypatch.setattr(settings, "operator_pages_dir", "")
    with caplog.at_level(logging.INFO, logger="app.core.operator_pages"):
        operator_pages.log_status()
    assert [r.levelno for r in caplog.records] == [logging.INFO]
    assert "OPERATOR_PAGES_DIR is not set" in caplog.text


# ── With texts: the operator's page ──────────────────────────────────────────


def test_page_shows_the_operators_text_under_the_apps_heading(client, pages_dir):
    body = (
        '<p>Sample policy.</p>\n<section id="cookies"><h2>2. Cookies</h2><p>None.</p></section>\n'
    )
    _write(pages_dir, "privacy.en.html", "<p><small>Last updated: 2026-01-01</small></p>\n" + body)
    r = client.get("/en/privacy")
    assert r.status_code == 200
    assert body in r.text, "the text is not inserted as it is"
    main = BeautifulSoup(r.text, "html.parser").find("main")
    header = main.find(attrs={"data-component": "page-header"})
    assert header.find("h1").get_text() == "Privacy Policy"
    assert "Last updated: 2026-01-01" in header.get_text()
    assert len(main.find_all("h1")) == 1
    assert main.find(id="cookies").find_parent(attrs={"lang": "en"}) is not None


def test_a_text_without_the_opening_line_has_no_line_under_the_heading(client, pages_dir):
    _write(pages_dir, "terms.en.html", _PAGE)
    main = _soup(client, "/en/terms").find("main")
    header = main.find(attrs={"data-component": "page-header"})
    assert header.find("h1").get_text() == "Terms of Use"
    assert header.find("p") is None
    assert "Sample text." in main.get_text()


def test_the_text_is_never_evaluated_as_a_template(client, pages_dir):
    _write(pages_dir, "terms.en.html", "<p>{{ 7*7 }} {% if true %}x{% endif %}</p>\n")
    r = client.get("/en/terms")
    assert "{{ 7*7 }} {% if true %}x{% endif %}" in r.text
    assert "49" not in BeautifulSoup(r.text, "html.parser").find("main").get_text()


def test_a_script_in_the_text_cannot_run(client, pages_dir):
    """The text is trusted like the settings, so it is not filtered; the
    Content-Security-Policy keeps an inline script from running anyway."""
    _write(pages_dir, "terms.en.html", "<p>Text.</p><script>alert(1)</script>\n")
    r = client.get("/en/terms")
    script_src = re.search(r"script-src ([^;]*)", r.headers["content-security-policy"]).group(1)
    assert "'unsafe-inline'" not in script_src


def test_one_language_serves_both_with_its_own_lang(client, pages_dir):
    _write(pages_dir, "impressum.de.html", "<p><small>Angaben gemäß § 5 DDG.</small></p>\n" + _PAGE)
    for url in ("/de/impressum", "/en/imprint", "/impressum", "/imprint"):
        main = _soup(client, url).find("main")
        assert "Sample text." in main.get_text(), url
        assert main.find("section").find_parent(attrs={"lang": "de"}) is not None, url
        assert main.find("span", attrs={"lang": "de"}).get_text() == "Angaben gemäß § 5 DDG.", url
    # Linked in both languages, under each language's spelling.
    assert 'href="/en/imprint"' in client.get("/en/").text
    assert 'href="/de/impressum"' in client.get("/de/").text


def test_each_page_exists_on_its_own(client, pages_dir, accounts_on):
    _write(pages_dir, "terms.en.html", _PAGE)
    assert client.get("/en/terms").status_code == 200
    assert client.get("/en/privacy").status_code == 404
    assert client.get("/en/imprint").status_code == 404
    footer = client.get("/en/").text.split("<footer", 1)[1]
    assert 'href="/en/terms"' in footer
    assert 'href="/en/privacy"' not in footer and 'href="/en/imprint"' not in footer
    hint = _soup(client, "/en/register").find(id="reg-btn").find_next("p")
    assert (
        " ".join(hint.get_text().split()) == "By creating an account, you accept our Terms of Use."
    )
    assert [a["href"] for a in hint.find_all("a")] == ["/en/terms"]


def test_unprefixed_urls_answer_without_a_redirect(client, operator_pages):
    for url in ("/impressum", "/imprint", "/privacy", "/terms"):
        assert client.get(url, follow_redirects=False).status_code == 200, url


def test_an_edited_text_shows_on_the_next_request(client, pages_dir):
    _write(pages_dir, "terms.en.html", "<p>First version.</p>\n")
    assert "First version." in client.get("/en/terms").text
    _write(pages_dir, "terms.en.html", "<p>The second, longer version.</p>\n")
    path = pages_dir / "terms.en.html"
    stamp = path.stat().st_mtime_ns + 2_000_000_000
    os.utime(path, ns=(stamp, stamp))  # coarse file-system clocks: move it on
    assert "The second, longer version." in client.get("/en/terms").text


def test_a_byte_order_mark_is_dropped(client, pages_dir):
    _write(pages_dir, "terms.en.html", "﻿<p><small>Last updated: 2026-01-01</small></p>\n" + _PAGE)
    r = client.get("/en/terms")
    assert "﻿" not in r.text
    header = BeautifulSoup(r.text, "html.parser").find(attrs={"data-component": "page-header"})
    assert "Last updated: 2026-01-01" in header.get_text()


# ── Files that can't be a page ───────────────────────────────────────────────


@pytest.mark.parametrize(
    "content, reason",
    [
        ("", "empty"),
        ("  \n", "empty"),
        ("<p><small>Last updated: 2026-01-01</small></p>\n", "empty"),
        (b"<p>Gr\xfc\xdfe</p>", "not UTF-8"),
        ("<p>" + "x" * MAX_BYTES + "</p>", "larger than"),
    ],
    ids=["empty", "blank", "only-the-line", "latin-1", "too-large"],
)
def test_a_file_that_cannot_be_a_page_is_skipped_with_a_warning(
    client, pages_dir, caplog, content, reason
):
    _write(pages_dir, "privacy.en.html", content)
    with caplog.at_level(logging.WARNING, logger="app.core.operator_pages"):
        assert client.get("/en/privacy").status_code == 404
        assert not operator_pages.available("privacy")
    assert "privacy.en.html" in caplog.text and reason in caplog.text


def test_only_a_regular_file_is_opened(client, pages_dir, caplog):
    """A folder in place of a file is no page, and it is not even opened: a
    pipe under the same name would block the request."""
    (pages_dir / "privacy.en.html").mkdir()
    with caplog.at_level(logging.WARNING, logger="app.core.operator_pages"):
        assert client.get("/en/privacy").status_code == 404
    assert "cannot be read" not in caplog.text


_OWN_PERMISSIONS = pytest.mark.skipif(
    sys.platform == "win32" or os.geteuid() == 0,
    reason="needs file permissions that bind the tests' own user",
)


def _link(link, target) -> None:
    try:
        os.symlink(target, link)
    except OSError:  # Windows lets only some accounts create links
        pytest.skip("this system does not let the tests create symbolic links")


def test_a_link_out_of_the_folder_is_not_followed(client, pages_dir, tmp_path_factory, caplog):
    """A link may lead anywhere, /proc/self/environ included: only a file in
    the folder is a page."""
    outside = tmp_path_factory.mktemp("outside") / "privacy.en.html"
    outside.write_text(_PAGE, encoding="utf-8", newline="\n")
    _link(pages_dir / "privacy.en.html", outside)
    with caplog.at_level(logging.WARNING, logger="app.core.operator_pages"):
        assert client.get("/en/privacy").status_code == 404
    assert "privacy.en.html: a link to a file outside OPERATOR_PAGES_DIR" in caplog.text


def test_a_link_within_the_folder_is_followed(client, pages_dir):
    """A Kubernetes ConfigMap arrives as links into a subfolder."""
    (pages_dir / "..data").mkdir()
    _write(pages_dir / "..data", "privacy.en.html", _PAGE)
    _link(pages_dir / "privacy.en.html", pages_dir / "..data" / "privacy.en.html")
    assert "Sample text." in _soup(client, "/en/privacy").get_text()


@_OWN_PERMISSIONS
def test_a_file_made_readable_shows_on_the_next_request(client, pages_dir):
    """Fixing a file's permissions changes only its ctime; the page shows
    without a restart all the same."""
    _write(pages_dir, "privacy.en.html", _PAGE)
    path = pages_dir / "privacy.en.html"
    path.chmod(0)
    assert client.get("/en/privacy").status_code == 404
    time.sleep(0.05)  # coarse file-system clocks: let the ctime move on
    path.chmod(0o644)
    assert "Sample text." in _soup(client, "/en/privacy").get_text()


def test_an_unknown_page_name_is_an_error():
    """A typo in a template would hide a link for good; it fails instead."""
    with pytest.raises(ValueError):
        operator_pages.available("imprint")


# ── Start-up log ─────────────────────────────────────────────────────────────


def test_start_up_log_names_the_pages_and_a_missing_language(pages_dir, caplog):
    _write(pages_dir, "privacy.de.html", _PAGE)
    _write(pages_dir, "privacy.en.html", _PAGE)
    _write(pages_dir, "terms.de.html", _PAGE)
    with caplog.at_level(logging.INFO, logger="app.core.operator_pages"):
        operator_pages.log_status()
    info = [r.getMessage() for r in caplog.records if r.levelno == logging.INFO]
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(info) == 1 and "privacy (de, en); terms (de)" in info[0]
    assert warnings == ["terms has no text in en: those visitors get it in de"]


@pytest.mark.parametrize("state", ["missing", "empty"])
def test_start_up_log_reports_a_folder_without_pages_as_an_error(
    tmp_path, monkeypatch, caplog, state
):
    folder = tmp_path / "legal-pages"
    if state == "empty":
        folder.mkdir()
    monkeypatch.setattr(settings, "operator_pages_dir", str(folder))
    with caplog.at_level(logging.INFO, logger="app.core.operator_pages"):
        operator_pages.log_status()
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert "no imprint, privacy policy or terms of use" in caplog.text


@_OWN_PERMISSIONS
def test_start_up_log_reports_a_folder_it_may_not_reach(tmp_path, monkeypatch, caplog):
    """A folder behind one the app may not enter is an error in the log, and
    the start goes on."""
    closed = tmp_path / "closed"
    (closed / "legal-pages").mkdir(parents=True)
    monkeypatch.setattr(settings, "operator_pages_dir", str(closed / "legal-pages"))
    closed.chmod(0)
    try:
        with caplog.at_level(logging.INFO, logger="app.core.operator_pages"):
            operator_pages.log_status()
    finally:
        closed.chmod(0o755)  # so the test's folder can be removed
    assert [r.levelno for r in caplog.records] == [logging.ERROR]
    assert "is no folder the app can reach" in caplog.text
