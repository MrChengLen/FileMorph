### Changed — deleting an account: five requests an hour per account, failed confirmations on record

`DELETE /api/v1/auth/account` now also counts per account: five requests an
hour, wherever they come from, on top of one a minute per IP address. Failed
sign-ins do not count there. The message for too many attempts names both
waits.

- A deletion refused for the password or the email address is recorded in
  the audit log as `auth.account_deletion.failure`, with the account's id and
  nothing that was entered.
- The only active admin gets the same answer (`409`) whether or not the
  password and the email address match.
- Limits per account answer `401` when the access token has expired since it
  was checked.
- `docs/gdpr-account-deletion-design.md` lists what the dialog shows for each
  answer of the server.
