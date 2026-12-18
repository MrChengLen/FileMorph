# SPDX-License-Identifier: AGPL-3.0-or-later
"""A budget of failed sign-ins per email address.

The login route's own limits count per client IP: an IPv6 client per /64,
and per /48 on top. A client with many addresses (a botnet, many IPv6
networks) still gets many budgets, so this one counts the attempts with one
address, wherever they come from: 10 in the 15 minutes from the first. That
leaves a person who mistypes their password room to spare and an attacker
at most 10 guesses at an account per 15-minute window.

An attempt counts before its password is checked: counted only after it had
failed, parallel requests could all pass while bcrypt runs. A successful
sign-in, and a password reset, start the count afresh. An address without
an account counts the same way, so the answer never tells whether it has one.

Past the budget, a sign-in with the address is refused even with the right
password, until the 15 minutes from the first counted attempt are over.
Someone else's attempts can therefore hold up a new sign-in for at most
that long once they stop; signed-in sessions and API keys keep working.

The key is an HMAC of the address with A–Z in lower case, as the sign-in
looks the account up, never the address itself, and nothing here is
logged. Like every other limit it sits in the limiter's storage — in
memory, so a restart starts it afresh — and is off whenever the limiter
is (``RATELIMIT_ENABLED=0``).
"""

import hashlib
import hmac

from fastapi import HTTPException, status
from limits import parse

from app.core.config import settings
from app.core.rate_limit import limiter

_LOGIN_BUDGET = parse("10/15 minutes")
_LOGIN_BUDGET_SCOPE = "failed-login"
_BUDGET_SPENT_DETAIL = (
    "Too many failed sign-ins with this email address. "
    "Please try again in 15 minutes, or reset your password."
)


def login_attempt_key(address: str) -> str:
    """The budget's key for ``address``: an HMAC of it, never the address.

    ``address`` comes folded as the sign-in folds it to look the account up
    (``fold_email`` in ``app/db/email_case.py``): every spelling of one
    account, whatever the case of A–Z, shares one count. Another
    spelling the lookup tells apart (a ``+tag``, a dot, another domain) is
    another account with a count of its own. The label in the message keeps
    these digests apart from anything else signed with the same secret."""
    digest = hmac.new(
        settings.jwt_secret.encode(),
        f"{_LOGIN_BUDGET_SCOPE}:{address}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return f"login:{digest}"


def require_login_budget(address: str) -> None:
    """Count one sign-in attempt with ``address`` (folded as for
    ``login_attempt_key``); a ``429`` once it is over budget.

    Without ``Retry-After``: when the budget frees up depends on the first
    attempt with the address, which need not have been the caller's."""
    if not limiter.enabled:
        return
    if not limiter.limiter.hit(_LOGIN_BUDGET, login_attempt_key(address), _LOGIN_BUDGET_SCOPE):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=_BUDGET_SPENT_DETAIL
        )


def clear_login_budget(address: str) -> None:
    """Start the count for ``address`` (folded as for ``login_attempt_key``)
    afresh: its owner has just proved who they are."""
    if not limiter.enabled:
        return
    limiter.limiter.clear(_LOGIN_BUDGET, login_attempt_key(address), _LOGIN_BUDGET_SCOPE)
