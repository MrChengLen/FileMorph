# Email Setup (Cloud Edition)

FileMorph's Cloud-overlay features — user registration with email verification,
password reset, notes about new passkeys, account-deletion confirmation, and
(optionally) Stripe billing
receipts — depend on outbound SMTP. This guide walks through configuring it for
a self-hosted deployment.

The Community Edition (anonymous-tier conversion / compression with API keys)
needs none of this. If you don't run the user-account features, leave the
`SMTP_*` envs empty and skip this document.

---

## What needs SMTP

| Feature | Endpoint | What email carries |
|---|---|---|
| Registration | `POST /api/v1/auth/register` | For a new address, a link to `/complete-registration`, where the user chooses a password and the account is created with its address confirmed. **24-hour TTL.** For an address that has an account, a note to its owner instead, with links to sign in and to choose a new password (a deactivated account gets nothing). Every address gets the same `202`, so the answer doesn't tell which mail went out. Counts toward the address's 10 account emails a day. |
| Email verification | `POST /api/v1/auth/resend-verification` | For an account whose address is unconfirmed (it was registered while the server sent no mail): one-time link binding the verify-token to the user's email-at-issuance. **7-day TTL.** A signed-in user can ask for a new one at most 3 times a minute and 5 times a day, counted per account; a request that fails because the mail server did not take the mail counts too. Each address also gets at most 10 account emails in 24 hours — sign-up, verification and password-reset emails together, counted from the first; see [Account emails per address](./api-reference.md#account-emails-per-address). |
| Password reset | `POST /api/v1/auth/forgot-password` | Single-use reset link. **30-minute TTL**, invalidated by the next password change (hash-version pin). Counts toward the address's 10 account emails a day; past them the endpoint still answers `200` but sends nothing. |
| New passkey | `POST /api/v1/auth/passkeys` | A note to the account's owner that a passkey was added and when, with a link to `/forgot-password` in case it wasn't them. Always sent; it does not count toward the 10 account emails a day. |
| Account-deletion confirmation | `DELETE /api/v1/auth/account` | Post-commit notification with the user-facing support contact. Always sent; it does not count toward the 10 account emails a day. |
| Dunning / payment-failed | Stripe `invoice.payment_failed` webhook | "Update your card" notice, sent once per dunning cycle while Stripe retries the charge. |
| Cancellation confirmation | `POST /api/v1/billing/cancellation` | The § 312k BGB confirmation of an online cancellation — what was declared, when it arrived, and when the contract is to end — sent at once: to the account's own address when the entered one belongs to an account, otherwise to the address entered, then without repeating a free-text reason. Cancellations that need manual handling, and any confirmation that could not be sent, also go to the operator inbox (`CONTACT_FORM_RECIPIENT_EMAIL`, else `SMTP_REPLY_TO`, else `SMTP_FROM_EMAIL`). |
| Billing receipts | Stripe Customer Portal | Stripe sends these directly via the customer portal — FileMorph itself only sends the transactional mail above. |
| Contact form | `POST /api/v1/contact` | Operator notification carrying the visitor's message; `Reply-To` is set to the visitor so the operator can answer directly. |

**Locale.** All of the above are rendered in the recipient's `preferred_lang`
(`de` / `en`) — seeded at registration from the locale the user signed up in,
changeable from the dashboard, and `PUT /api/v1/auth/account/language`. When it
is unset (NULL) the operator default `LANG_DEFAULT` applies. The dunning mail
fires from a Stripe webhook with no HTTP request to derive a locale from, which
is exactly why the column exists. The cancellation confirmation falls back to the
language of the page it was sent from — not `LANG_DEFAULT` — when the address
belongs to no account or the account has no saved language.

If `SMTP_HOST` is empty, every feature above except the contact form and
`/resend-verification` degrades gracefully — they return their normal success
status regardless, and the outbound send is silently skipped:

- `/forgot-password` still returns `200`.
  `send_email()` sees `SMTP_HOST` is empty, logs `send_email skipped —
  SMTP not configured (to_domain=…)` at WARNING and returns
  without sending — no exception reaches the route, so there is no
  error status to surface. `/forgot-password` is deliberately
  enumeration-safe: it always returns the same generic response whether
  the address exists, the user is inactive, the email was skipped, or the
  address has had its 10 account emails for the day,
  so the response alone never tells a caller which case occurred — check
  the application log to see what actually happened. The reset email
  itself is sent after the response.
- `/register` creates the account at once, with its address unconfirmed: no
  sign-up link could arrive. It then needs the password in the same request and
  answers `409` for an address that has an account, so without SMTP the answer
  tells whether an address is registered. Once SMTP is wired, the user can
  confirm the address via `/resend-verification`.
- `/resend-verification` returns `503`: the signed-in user asked for this one
  mail, so the route never reports one that did not go out (a failed delivery
  is a `503` as well). The dashboard offers the button only when `SMTP_HOST`
  is set.
- `/auth/passkeys` adds the passkey even if the note about it cannot be sent.
- `/auth/account` deletes the user even if the confirmation email cannot be sent;
  the deletion itself is the legally-binding action.
- `/billing/cancellation` still records the cancellation and returns `200`, but with
  `email_sent: false`, and the page asks the visitor to print or save the receipt
  instead. The confirmation email § 312k BGB requires cannot go out without SMTP,
  so a deployment that sells paid plans needs it.
- `/contact` answers `503`: a visitor must not be told "your message has been sent"
  when nobody will ever read it. The page says the form is not set up on this server,
  and — when `CONTACT_FORM_RECIPIENT_EMAIL` (or `SMTP_REPLY_TO` / `SMTP_FROM_EMAIL`) is
  set — names that address and offers a "Write an email instead" button that opens
  the visitor's own mail program with their subject and message filled in. Set SMTP
  once at setup for the form itself to work (the bot honeypot still answers `200`).

With `SMTP_HOST` set, signing up depends on delivery: if the mail server
refuses the sign-up link, `/register` still answers `202` (the answer must
not tell whether the address has an account), no account is created, and
the log has `register: link email failed (domain=…)` at ERROR. After
setting up mail (or upgrading), check delivery once, for example with a
password reset to your own address.

---

## Required environment variables

All documented in `.env.example`. The minimum for working transactional mail:

```env
SMTP_HOST=smtp.example.com           # your provider's SMTP relay
SMTP_PORT=587                        # 587 = STARTTLS, 465 = implicit SSL
SMTP_USERNAME=no-reply@example.com   # the auth user (often = FROM address)
SMTP_PASSWORD=...                    # provider-issued app password / SMTP secret
SMTP_FROM_EMAIL=no-reply@example.com # user-visible FROM address
SMTP_FROM_NAME=YourBrand             # display name in the From: header
SMTP_REPLY_TO=hallo@example.com      # optional; where users hit "reply"
CONTACT_FORM_RECIPIENT_EMAIL=hallo@example.com  # optional; /contact and manual-cancellation inbox — falls back to SMTP_REPLY_TO, then SMTP_FROM_EMAIL

APP_BASE_URL=https://your-domain.example.com  # used to build link URLs
```

`SMTP_FROM_EMAIL` and `SMTP_FROM_NAME` are what the recipient sees. There are
no hard-coded `@`-domains anywhere in the user-visible copy — every link, From:
address, and Reply-To: is taken from these variables. **Self-hosters ship their
own support identity end-to-end.**

If `SMTP_FROM_EMAIL` is empty, the sender falls back to `SMTP_USERNAME`. Set
both explicitly in production so the From: address never silently changes
because someone rotated the SMTP login.

---

## Picking a port (TLS mode)

The TLS mode is chosen by port, no extra flag:

- `SMTP_PORT=465` — implicit SSL from the first byte (`SMTPS`). Used by some
  legacy providers; less common today.
- `SMTP_PORT=587` — plain connect, then `STARTTLS` upgrade. The modern default.
  RFC 8314 § 3.3 recommends 587 for new deployments.

Some cloud providers (notably Hetzner Cloud at the time of writing) block
outbound port 465 for new accounts as anti-abuse, while leaving 587 open. If
your provider does the same, use 587 — it's the path of least friction. Open
465 only if your SMTP provider requires it and your hosting provider allows
the egress.

---

## Provider walk-throughs

The application talks to any RFC-compliant SMTP relay. Three common paths:

### A — Transactional ESP (Mailgun, Postmark, Brevo, ZeptoMail, Resend, …)

Best for production: deliverability is the ESP's full-time job, and you get
DKIM/SPF/DMARC alignment plus a deliverability dashboard.

Typical setup (vendor-specific values shown as placeholders):

```env
SMTP_HOST=smtp.<provider>.com
SMTP_PORT=587
SMTP_USERNAME=<api-username-or-token-key>
SMTP_PASSWORD=<api-token>
SMTP_FROM_EMAIL=no-reply@your-domain.example.com
SMTP_FROM_NAME=YourBrand
SMTP_REPLY_TO=hallo@your-domain.example.com
```

Verify the sending domain (`your-domain.example.com`) in the provider's
console before going live — most ESPs reject `From:` addresses on
unverified domains, and some put unverified senders into a sandbox mode
that only delivers to pre-allowlisted recipients.

### B — Mailbox provider's SMTP (Zoho Mail, Fastmail, Gmail Workspace, Mailbox.org, …)

Workable for low volume. The `From:` must usually match the authenticated
mailbox or a pre-configured alias.

```env
SMTP_HOST=smtp.<provider>.com
SMTP_PORT=587
SMTP_USERNAME=no-reply@your-domain.example.com
SMTP_PASSWORD=<app-password>          # NOT the account login password
SMTP_FROM_EMAIL=no-reply@your-domain.example.com
SMTP_FROM_NAME=YourBrand
SMTP_REPLY_TO=hallo@your-domain.example.com
```

Mailbox providers typically require an **app-specific password** rather than
the account login — generate it in the provider's security settings. They
also enforce per-mailbox sending caps; a high-volume deployment will outrun
them.

### C — Self-hosted relay (Postfix, Exim) on the same host

Possible but rarely worth it: residential-grade IP reputation makes
deliverability fragile, and you're now operating the SMTP stack on top of
the application stack.

```env
SMTP_HOST=127.0.0.1
SMTP_PORT=25                          # internal-only; not exposed externally
SMTP_USERNAME=                        # often empty for localhost relay
SMTP_PASSWORD=                        # often empty for localhost relay
SMTP_FROM_EMAIL=no-reply@your-domain.example.com
SMTP_FROM_NAME=YourBrand
```

Configure the local relay to forward via a reputable relay-host (your
ISP's smarthost, or a transactional ESP) so messages don't leave from a
residential IP block. Tighten port 25 to localhost-only at the OS firewall.

---

## Verifying the configuration

After setting the envs and restarting the container:

```bash
# Trigger a real password-reset email to a test account.
curl -X POST https://your-domain.example.com/api/v1/auth/forgot-password \
  -H "Content-Type: application/json" \
  -d '{"email": "your-real-inbox@example.com"}'
# Expected: 200 OK
# Expected: an email arrives at the inbox within seconds.
```

The request returns `200` either way (see "What needs SMTP" above), so a
successful-looking response does not by itself mean the email was sent —
check the application log for what actually happened. If no mail
arrives, check:

1. **Application log first.** Three possible lines: `send_email skipped
   — SMTP not configured` (WARNING — `SMTP_HOST` is empty; the container
   may not have picked up an `.env` change, or the overlay/unit file
   isn't passing it through), `send_email ok` (success — the message left
   for the provider; a delivery problem from here on is provider-side),
   or `send_email failed` (logged with `error=<type>`, the SMTP reply
   code — the codes, for refused recipients — or, for a connection
   problem, aiosmtplib's text naming host and port; the server's reply
   text is left out because it can quote the recipient, so the provider's
   delivery log has the full reason. `detail=header refused` means the
   mail library would not take an address or the subject, so no
   connection was made. The HTTP response stays generic).
   If none of the three shows but `mail budget: the address has had its
   emails for today (domain=…), none sent` (INFO) does, the address has had
   its 10 account emails in 24 hours: test with another address, or restart
   the app, which starts the count afresh.
2. **DNS / SPF / DKIM / DMARC** — for ESPs and mailbox providers, the
   sending domain must have valid SPF and DKIM records pointing at the
   provider, plus a DMARC policy. Without alignment, Gmail and Outlook
   silently drop or junk-folder the messages.
3. **Provider sandbox mode** — most ESPs ship new accounts in a sandbox
   that only delivers to pre-allowlisted recipients until the domain is
   verified.
4. **Outbound port** — confirm your hosting provider is not blocking
   the chosen port. Use `nc -vz <smtp-host> <port>` from inside the
   container to verify reachability.

---

## Privacy / DSGVO considerations

Outbound SMTP introduces a **sub-processor**: the provider that relays the
mail can read the recipient address, the message body, and the IP of the
sending host. List the provider in your own
[`docs/sub-processors.md`](sub-processors.md)-equivalent disclosure and
update your privacy policy accordingly.

The application sends **only** transactional content (auth flows + Stripe
receipts). It does not collect a marketing-consent flag, does not run
newsletter campaigns, and exposes no operator-side mailing surface. If you
add either, that's a new processing purpose under Art. 6 GDPR and needs its
own legal basis and disclosure.

The token TTLs documented above (`24 h` for the sign-up link, `30 min`
for password reset, `7 d` for email verification) are conservative; operators with stricter security
policies can lower them by editing
[`app/core/tokens.py`](https://github.com/MrChengLen/FileMorph/blob/main/app/core/tokens.py).

---

## See also

- [`docs/installation.md`](installation.md) — env-var overview during initial setup
- [`docs/self-hosting.md`](self-hosting.md) — production deployment & reverse-proxy
- [`docs/api-reference.md`](api-reference.md) — auth endpoint contract incl. token TTLs
- [`docs/sub-processors.md`](sub-processors.md) — what to disclose if you accept users
- [`.env.example`](https://github.com/MrChengLen/FileMorph/blob/main/.env.example) — every supported variable with a one-line description
