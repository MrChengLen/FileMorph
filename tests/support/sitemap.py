# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sitemap as a crawler reads it: the index at /sitemap.xml, then each
sitemap the index lists."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

LOC = re.compile(r"<loc>([^<]+)</loc>")


def _body(client: TestClient, path: str) -> str:
    # A sitemap that does not answer would let a check that a page is not listed
    # pass unseen.
    r = client.get(path)
    assert r.status_code == 200, path
    return r.text


def sitemap_bodies(client: TestClient) -> dict[str, str]:
    """The index and every sitemap it lists, by path."""
    index = _body(client, "/sitemap.xml")
    bodies = {"/sitemap.xml": index}
    for loc in LOC.findall(index):
        path = urlsplit(loc).path
        bodies[path] = _body(client, path)
    return bodies


def sitemap_locs(client: TestClient) -> list[str]:
    """Every page URL the sitemaps list, in their order."""
    bodies = sitemap_bodies(client)
    del bodies["/sitemap.xml"]
    return [loc for body in bodies.values() for loc in LOC.findall(body)]
