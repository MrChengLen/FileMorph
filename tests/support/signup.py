# SPDX-License-Identifier: AGPL-3.0-or-later
"""Sign up as a visitor does where mail is set up: the address first, then
the password on the page the emailed link opens (``/complete-registration``).

``mail`` is the ``AsyncMock`` that stands in for ``send_email``. The
TestClient runs a response's background tasks before it returns, so the mail
of a request is captured by the time ``client.post`` comes back.
"""

from __future__ import annotations

import re
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient
from httpx import Response

REGISTER = "/api/v1/auth/register"
COMPLETE = "/api/v1/auth/complete-registration"

_LINK = re.compile(r"/complete-registration#token=([A-Za-z0-9._-]+)")


def signup_token(mail: AsyncMock) -> str:
    """The token of the sign-up link in the last mail sent."""
    match = _LINK.search(mail.await_args.kwargs["text"])
    assert match, "the last mail holds no sign-up link"
    return match.group(1)


def register_by_link(
    client: TestClient, mail: AsyncMock, email: str, password: str, **kwargs: object
) -> Response:
    """Ask for the link, then finish with ``password``: the answer of
    ``/complete-registration``. ``kwargs`` go with both requests (headers)."""
    res = client.post(REGISTER, json={"email": email}, **kwargs)
    assert res.status_code == 202, res.text
    return client.post(COMPLETE, json={"token": signup_token(mail), "password": password}, **kwargs)
