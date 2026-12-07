### Fixed — deleted accounts kept for the tax records no longer count as live accounts

When a paid account is deleted, its row stays for the tax records (HGB §257,
AO §147) in a restricted state. A few places still treated such a row like a
live account:

- Deleting the account now writes the whole restricted state in one
  statement. Before, a change made after the sign-in had loaded the account
  (an admin role given meanwhile, a confirmed address, a language, a
  subscription status) could stay on the deleted row.
- Deleting a paid account now also unlinks its AI usage history, as it
  already did for conversions and usage counts. Before, those rows stayed
  linked to the row kept for the tax records.
- Password reset and email confirmation answer a link for a deleted account
  like a link for an unknown one ("invalid or has expired"), even if the row
  was switched back on. Before, only the deactivation stopped them.
- When the last active admin deletes their account, a deleted account no
  longer counts as another admin, even if it was switched back on with the
  admin role.
- `scripts/promote_admin.py` no longer makes a deleted account an admin (it
  did, and reported "Promoted"), and it no longer stops with an error when
  the address was used to sign up again: it promotes the live account.
