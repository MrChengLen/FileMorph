### Changed — an email address is one account, whatever its case

`Anna@example.com` and `anna@example.com` could be two accounts: the part
before the `@` counted as typed, and signing in needed it exactly as
registered. Now an address is one account whatever the case of its
letters A–Z; other letters count as typed, so a lookalike such as `İ`
never stands for `I`:

- Registering an address that has an account in another case is refused,
  as registering it again as typed is.
- Signing in and the admin script (`scripts/promote_admin.py`) find the
  account whatever the case typed, as a password reset and the
  cancellation form already did. Addresses stay stored as typed, and
  emails go to the address as it was registered.
- Failed sign-ins count for the address in any case: the 10 attempts in
  15 minutes are shared by all its spellings in upper and lower case.

Updating a self-hosted instance: migration `016_email_case_insensitive`
makes an address unique among live accounts whatever the case of A–Z.
If two live accounts have addresses that differ only in case, it stops
without changing anything and the container does not start;
`docs/self-hosting.md` ("Updating") says how to find and resolve them.
