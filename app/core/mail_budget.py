# SPDX-License-Identifier: AGPL-3.0-or-later
"""A daily budget of account emails per recipient address.

Registering mails a sign-up link, or a note to the owner of a taken address,
to whatever address the visitor types, and forgot-password mails a reset link
to any registered one. The route limits count per IP or per account, so
neither bounds one address: a new IP, a deleted and re-registered account, or
another spelling of the address ("anna+1@…") each starts a fresh count.
Registering, a new verification email and forgot-password therefore also
share one budget per recipient: 10 emails in the 24 hours from the first. The
confirmation of an account deletion and the note about a new passkey are not
counted: they tell the owner what was just done to the account, so they are
never held back. Both need the account's password. Deleting is limited per IP
as well; accounts registered for spellings of one address can still each add
one uncounted confirmation (docs/threat-model.md). Passkeys are limited to 20
a day per account.

The key is an HMAC of the normalised address, never the address itself, so
the limiter's storage holds no address; the log line here names the domain
only. The budget sits in the limiter's storage like every other limit — in
memory, so a restart starts it afresh — and is off whenever the limiter is
(``RATELIMIT_ENABLED=0``).
"""

import hashlib
import hmac
import logging

from fastapi import HTTPException, status
from limits import parse

from app.core.config import settings
from app.core.rate_limit import limiter

logger = logging.getLogger(__name__)

_MAIL_BUDGET = parse("10/day")
_MAIL_BUDGET_SCOPE = "mail-recipient"
# Gmail ignores dots in the local part, and googlemail.com is the same inbox.
_GMAIL_DOMAINS = frozenset({"gmail.com", "googlemail.com"})
_BUDGET_SPENT_DETAIL = "Too many emails to this address today. Please try again tomorrow."


def mail_recipient_key(address: str) -> str:
    """The budget's key for ``address``: an HMAC of it, never the address.

    Spellings that reach one inbox share a key: the address is lower-cased,
    a ``+tag`` is cut from the local part, and Gmail's dots and its
    googlemail.com alias are folded. The label in the message keeps these
    digests apart from anything else signed with the same secret."""
    local, _, domain = address.strip().lower().rpartition("@")
    local = local.split("+", 1)[0]
    if domain in _GMAIL_DOMAINS:
        local, domain = local.replace(".", ""), "gmail.com"
    digest = hmac.new(
        settings.jwt_secret.encode(),
        f"{_MAIL_BUDGET_SCOPE}:{local}@{domain}".encode(),
        hashlib.sha256,
    ).hexdigest()
    return f"mail-to:{digest}"


def spend_mail_budget(address: str) -> bool:
    """Count one account email to ``address``; ``False`` once its day is spent.

    A route that must not tell the caller (forgot-password, register by
    email) skips the email on ``False``; the others use
    ``require_mail_budget``."""
    if not limiter.enabled:
        return True
    if limiter.limiter.hit(_MAIL_BUDGET, mail_recipient_key(address), _MAIL_BUDGET_SCOPE):
        return True
    logger.info(
        "mail budget: the address has had its emails for today (domain=%s), none sent",
        address.rpartition("@")[2].lower(),
    )
    return False


def require_mail_budget(address: str) -> None:
    """``spend_mail_budget`` for a route that may tell the caller: a ``429``.

    Without ``Retry-After``: when the budget frees up depends on the first
    email to the address, which need not have been the caller's."""
    if not spend_mail_budget(address):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=_BUDGET_SPENT_DETAIL
        )
