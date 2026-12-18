# SPDX-License-Identifier: AGPL-3.0-or-later
"""Public ``/contact`` form endpoint.

Anonymous and stateless. A submission is emailed to the operator
(recipient resolved from ``CONTACT_FORM_RECIPIENT_EMAIL`` →
``SMTP_REPLY_TO`` → ``SMTP_FROM_EMAIL``) with ``Reply-To`` set to the
submitter so the operator can answer directly — that two-way reachability
is what lets a contact form stand in for a phone number under German
DDG §5 / ECJ C-298/07.

The message body is **never persisted**. The only record kept is an audit
event (``contact.message.received``) with the submitter's browser locale.
Nothing derived from their address goes into it: the payload sits in the
hash chain and could not be erased on request. Even that event is skipped on a
deployment without ``DATABASE_URL`` (``record_event`` opens its own
session), so the form works on the Community edition too.

Spam controls — no external captcha (the project promises "no external
resources"):

* a hidden honeypot field (``website``). A non-empty value still gets the
  normal ``200`` — but no email and no audit event — so a bot believes it
  succeeded and stops, without learning it was detected.
* a ``5/hour`` per-IP rate limit, and ``20/hour`` per /48 for an IPv6
  client.
* a 20-character minimum on the message, plus length caps on every field.

This endpoint deliberately returns ``502`` (not the generic ``200`` that
``/forgot-password`` returns on a send failure): there is no enumeration
concern here, and the user genuinely needs to know whether the message got
through — on failure the UI hands them the direct-email fallback. For the
same reason it returns ``503`` on a deployment without SMTP: ``send_email``
would skip the mail there, and a ``200`` would tell the visitor their message
was sent when nobody will ever read it (docs/email-setup.md says how to set
SMTP up).
"""

from __future__ import annotations

import html as html_mod
import logging

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, EmailStr, Field

from app.core import email as email_mod
from app.core.audit import record_event as audit_record
from app.core.i18n import resolve_locale
from app.core.rate_limit import client_site_key, limiter, not_ipv6_client

logger = logging.getLogger(__name__)

router = APIRouter(tags=["Contact"])

# Subject of the operator mail: the prefix, then the visitor's subject.
_SUBJECT_PREFIX = "[FileMorph Kontakt]"
_DEFAULT_SUBJECT = "Nachricht über das Kontaktformular"
_NO_NAME = "(kein Name angegeben)"


class ContactRequest(BaseModel):
    name: str = Field("", max_length=120)
    email: EmailStr
    subject: str = Field("", max_length=160)
    message: str = Field(..., min_length=20, max_length=5000)
    # Honeypot. NOT enforced by the schema on purpose — a 422 would leak
    # the field name (the validation-error handler echoes ``loc``) and
    # tell the bot it was caught. Accepted and bounded; the endpoint
    # checks it and silently drops a non-empty value with a fake 200.
    website: str = Field("", max_length=200)


@router.post("/contact", status_code=status.HTTP_200_OK)
@limiter.limit("20/hour", key_func=client_site_key, exempt_when=not_ipv6_client)
@limiter.limit("5/hour")
async def submit_contact(request: Request, body: ContactRequest):
    if body.website.strip():
        # Honeypot tripped: return the same 200 a successful send returns,
        # but do nothing — no email, no audit event, no IP in the log.
        logger.info("contact: honeypot tripped, dropping submission")
        return {"detail": "Message sent."}

    if not email_mod.smtp_configured():
        # send_email would skip the mail and the form would say "sent": a
        # false success. Nothing is received, so no audit event either.
        logger.warning("contact: SMTP not configured, the form cannot deliver")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The contact form is not set up on this server — please email us directly.",
        )

    locale = resolve_locale(request)
    await audit_record(
        "contact.message.received",
        payload={"locale": locale},
    )

    # The subject goes into a mail header, which must stay on one line:
    # EmailMessage refuses a value with any break str.splitlines() knows
    # (U+2028 and NEL included), and the message would not go out.
    # split() also drops the whitespace at both ends.
    subject = " ".join(body.subject.split()) or _DEFAULT_SUBJECT
    subject_line = f"{_SUBJECT_PREFIX} {subject}"
    name_line = body.name.strip() or _NO_NAME
    text = (
        f"Name: {name_line}\nE-Mail: {body.email}\nSprache: {locale}\n---\n{body.message.strip()}\n"
    )
    # The operator-notification email is a plain f-string — it does NOT
    # go through an autoescaping Jinja env — so user content must be
    # escaped here. A <pre> wrapper is the lowest-surface-area way to
    # satisfy send_email's html= argument while preserving line breaks.
    html_body = (
        '<pre style="white-space:pre-wrap;font-family:inherit;margin:0">'
        + html_mod.escape(text)
        + "</pre>"
    )

    recipient = email_mod.operator_recipient()
    try:
        await email_mod.send_email(
            to=recipient,
            subject=subject_line,
            html=html_body,
            text=text,
            reply_to=body.email,
        )
    except email_mod.EmailSendError:
        recipient_domain = recipient.split("@", 1)[-1] if "@" in recipient else "unknown"
        logger.exception("contact: delivery failed (recipient_domain=%s)", recipient_domain)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Couldn't send your message right now — please email us directly.",
        )

    return {"detail": "Message sent."}
