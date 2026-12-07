# SPDX-License-Identifier: AGPL-3.0-or-later
"""PR-i18n-3: ``PUT /api/v1/auth/account/language`` — email-language preference.

Database: the shared Cloud test database (``cloud_db``, tests/support/db.py), emptied before every test.

Pinned:

* a logged-in user can set ``preferred_lang`` to a supported locale; the
  column is persisted and ``GET /auth/me`` reflects it;
* an unsupported value is a 422 (Pydantic validator) and leaves the column
  untouched;
* the route requires auth (no bearer → 401).
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import select

from app.core.auth import hash_password
from app.db.models import User

from tests.support.db import TestSession, cloud_db

_db = cloud_db()


async def _insert_user(*, email: str, preferred_lang: str | None = None) -> User:
    async with TestSession() as s:
        user = User(
            email=email,
            password_hash=hash_password("initial-password"),
            preferred_lang=preferred_lang,
        )
        s.add(user)
        await s.commit()
        await s.refresh(user)
        return user


async def _preferred_lang(email: str) -> str | None:
    async with TestSession() as s:
        r = await s.execute(select(User).where(User.email == email))
        return r.scalar_one().preferred_lang


def _login(client, email: str) -> str:
    res = client.post("/api/v1/auth/login", json={"email": email, "password": "initial-password"})
    assert res.status_code == 200, res.text
    return res.json()["access_token"]


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# ── Happy path ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("lang", ["de", "en"])
def test_set_preferred_language_persists(client, lang):
    asyncio.run(
        _insert_user(email="lang@example.com", preferred_lang="en" if lang == "de" else "de")
    )
    token = _login(client, "lang@example.com")

    res = client.put(
        "/api/v1/auth/account/language",
        json={"preferred_lang": lang},
        headers=_auth(token),
    )
    assert res.status_code == 200, res.text
    assert res.json()["preferred_lang"] == lang
    assert asyncio.run(_preferred_lang("lang@example.com")) == lang

    me = client.get("/api/v1/auth/me", headers=_auth(token))
    assert me.status_code == 200
    assert me.json()["preferred_lang"] == lang


def test_set_preferred_language_rejects_unsupported(client):
    asyncio.run(_insert_user(email="bad@example.com", preferred_lang="de"))
    token = _login(client, "bad@example.com")

    res = client.put(
        "/api/v1/auth/account/language",
        json={"preferred_lang": "zz"},
        headers=_auth(token),
    )
    assert res.status_code == 422, res.text
    # column unchanged
    assert asyncio.run(_preferred_lang("bad@example.com")) == "de"


def test_set_preferred_language_requires_auth(client):
    asyncio.run(_insert_user(email="noauth@example.com"))
    res = client.put("/api/v1/auth/account/language", json={"preferred_lang": "en"})
    assert res.status_code == 401
