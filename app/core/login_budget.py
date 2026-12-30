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
that long once they stop; signed-in sessions, passkeys and API keys keep
working. Signing in with a passkey names no address and guesses nothing, so
it neither counts here nor starts the count afresh.

Each refusal is counted per day (``refused.login.address``,
app/core/rate_limit.py), and the first refusal of an address in 15 minutes
is written to the audit log by the sign-in route
(``LoginBudgetSpent.first``): one entry per address and window, not one per
refused request. An entry that could not be written is tried again with the
next refusal (``forget_first_refusal``).

The key is an HMAC of the address with A–Z in lower case, as the sign-in
looks the account up, never the address itself, and nothing here is
logged; the first refusal is noted under the same key. Like every other
limit it sits in the limiter's storage — in memory, so a restart starts it
afresh — and is off whenever the limiter is (``RATELIMIT_ENABLED=0``).
"""

import hashlib
import hmac

from fastapi import HTTPException, status
from limits import parse

from app.core.config import settings
from app.core.rate_limit import limiter
from app.db.email_case import fold_email

_WINDOW = "15 minutes"
_LOGIN_BUDGET = parse(f"10/{_WINDOW}")
_LOGIN_BUDGET_SCOPE = "failed-login"
_BUDGET_SPENT_DETAIL = (
    "Too many failed sign-ins with this email address. "
    f"Please try again in {_WINDOW}, or reset your password."
)
# Spent by the first refusal of an address: later ones in the window from it
# are not the first.
_FIRST_REFUSAL = parse(f"1/{_WINDOW}")
_FIRST_REFUSAL_SCOPE = "failed-login-refused"


class LoginBudgetSpent(HTTPException):
    """The ``429`` for an address past its budget. ``first`` is true for the
    address's first refusal in 15 minutes."""

    def __init__(self, *, first: bool) -> None:
        super().__init__(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=_BUDGET_SPENT_DETAIL)
        self.first = first


def login_attempt_key(address: str) -> str:
    """The budget's key for ``address``: an HMAC of it, never the address.

    The key folds the address itself, as the sign-in folds it to look the
    account up (``fold_email`` in ``app/db/email_case.py``): every spelling
    of one account, whatever the case of A–Z, shares one count, also when a
    caller passes the address unfolded. Another spelling the lookup tells
    apart (a ``+tag``, a dot, another domain) is another account with a
    count of its own. The label in the message keeps these digests apart
    from anything else signed with the same secret."""
    digest = hmac.new(
        settings.jwt_secret.encode(),
        f"{_LOGIN_BUDGET_SCOPE}:{fold_email(address)}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return f"login:{digest}"


def require_login_budget(address: str) -> None:
    """Count one sign-in attempt with ``address`` (in any case of A–Z, see
    ``login_attempt_key``); ``LoginBudgetSpent`` (a ``429``) once it is over
    budget.

    Without ``Retry-After``: when the budget frees up depends on the first
    attempt with the address, which need not have been the caller's."""
    if not limiter.enabled:
        return
    key = login_attempt_key(address)
    if not limiter.limiter.hit(_LOGIN_BUDGET, key, _LOGIN_BUDGET_SCOPE):
        raise LoginBudgetSpent(first=limiter.limiter.hit(_FIRST_REFUSAL, key, _FIRST_REFUSAL_SCOPE))


def clear_login_budget(address: str) -> None:
    """Start the count for ``address`` (in any case of A–Z) afresh: its owner
    has just proved who they are. A refusal after that is a first one again."""
    if not limiter.enabled:
        return
    key = login_attempt_key(address)
    limiter.limiter.clear(_LOGIN_BUDGET, key, _LOGIN_BUDGET_SCOPE)
    limiter.limiter.clear(_FIRST_REFUSAL, key, _FIRST_REFUSAL_SCOPE)


def forget_first_refusal(address: str) -> None:
    """Make the next refusal for ``address`` (in any case of A–Z) a first
    one again: the audit entry for this one could not be written."""
    limiter.limiter.clear(_FIRST_REFUSAL, login_attempt_key(address), _FIRST_REFUSAL_SCOPE)
