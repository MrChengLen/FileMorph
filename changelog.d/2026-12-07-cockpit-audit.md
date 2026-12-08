### Security — admin cockpit: changes to an account go into the audit log, the user list has bounds

- Changing an account's tier, role or active status in the admin cockpit
  (`/cockpit`), and deactivating it, now writes two linked entries to the
  tamper-evident audit log: `cockpit.user.target` names the changed account,
  and `cockpit.user.updated` / `cockpit.user.deactivated` names the admin
  and records each changed setting's old and new value. Both name their
  account only by account ID, outside the hash, which deleting the account
  clears (an account kept for the tax records stays named); no ID or email
  address is in a payload. A request that changes nothing writes no entry.
  The entries are written before the change commits, so with
  `AUDIT_FAIL_CLOSED` a change that cannot be recorded is not made.
- The row lock taken for such a change is now `FOR NO KEY UPDATE`: the entry
  naming the account checks its row with `FOR KEY SHARE`, which `FOR UPDATE`
  would have kept waiting on Postgres.
- The user list refuses a search longer than 254 characters and a page past
  100,000 (`422`); the search field takes at most 254 characters.
- The privacy notice says so (§ 2h, § 9). § 9 also no longer lists the
  Stripe customer ID and the deletion date among what the cockpit shows: it
  has stopped showing them.
