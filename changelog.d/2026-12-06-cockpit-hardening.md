### Fixed — admin cockpit: load errors show, deleted accounts are left out

- The overview, the signups chart and the user list in the admin cockpit
  (`/cockpit`) no longer stay blank when they fail to load: each shows an
  error box with "Try again", which stays off while the part loads. The
  analytics card's error box gets the same "Try again", and the card no
  longer keeps the top conversion pairs and the failure rate of an earlier
  range after a failed load. Saving in the edit dialog and "Deactivate"
  also say so when the connection drops, and an expired sign-in leads to
  the login page instead of an empty cockpit.
- An account that was deleted but is kept for the tax records no longer
  shows in the cockpit's user list, search, tiles or signups chart, and
  the API refuses to change or deactivate it (`409`). Before, an admin
  could switch such an account back on.
- The cockpit's user list no longer sends each account's Stripe customer id
  to the browser; the page never showed it.
- The user search waits until the typing pauses instead of sending a
  request per key, which could run into the list's rate limit.
