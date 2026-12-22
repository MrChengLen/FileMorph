### Security — registering no longer tells whether an address has an account

Registering an address that had an account answered `409` "Email already
registered.", so anyone could find out whether an address had an account.
Registering also signed in at once, so whoever typed in someone else's
address held that account before its owner did.

Where the server sends mail (SMTP set up), registering now goes by email:

- The sign-up form asks for the email address only, and every address gets
  the same answer: "Check your inbox for an email with the next step."
- A new address gets an email with a link, valid for 24 hours, to choose a
  password on a page that shows the address the account is for. The
  account is created then, with its address confirmed, and the user is
  signed in.
- The owner of an address that has an account gets a note instead, with
  links to sign in and to choose a new password. A deactivated account gets
  nothing.
- These emails count toward the address's 10 account emails a day, as
  password resets do.
- The cockpit's "Registrations" card also shows how many sign-up links went
  out over the chosen window (a new daily counter, `registrations_started`,
  that names no address and, like the other usage counters,
  `METRICS_ENABLED=false` turns off).

For API clients this is a breaking change: `POST /api/v1/auth/register`
takes `{"email"}` and answers `202` without tokens (a `password` sent along
is not used, but must still be 8 to 128 characters), and the new
`POST /api/v1/auth/complete-registration` takes the token from the link and
the password and answers `201` with the tokens; like registering, it
takes 5 requests a minute per client and, from IPv6, 20 a minute per /48
network.
The audit log records the request as `auth.register.requested`, naming no
account, and registering no longer records
`auth.email_verification.requested`; finishing from the link records
`auth.register.success` and `auth.email_verification.completed`.
Without SMTP, registering works as before: the account is created at once
with its address unconfirmed, and a taken address gets `409`.

For operators: with SMTP set up, signing up now depends on delivery. If the
sign-up link cannot be sent, the visitor sees the same answer, no account
is created, and the log has `register: link email failed` at ERROR; after
upgrading, check delivery once, for example with a password reset to your
own address. The link is built from `APP_BASE_URL`: left at its default
(`http://localhost:8000`), it points to localhost and nobody can finish
signing up.

Two registrations of one address at the same moment could end in an error
(`500`) for the second; it now gets `409`.
