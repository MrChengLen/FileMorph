### Added — refused requests are counted, and the cockpit shows refused sign-ins

When a rate limit or the budget of failed sign-ins per email address refused
a request, only the Prometheus request counter counted the `429` — per route,
not per limit, and gone after a restart — so an ongoing attack on accounts
was easy to miss.

- Every request a route's rate limit or that budget refuses now adds one to a
  daily counter named after the route and the limit: per IP (an IPv6 client
  per /64), per IPv6 /48 network, per signed-in account, or per email address
  for sign-ins — for example `refused.login.address`. The counters name no
  address, IP or key; like the other usage counters, `METRICS_ENABLED=false`
  turns them off.
- The cockpit's "Anonymous analytics" section has a fourth card, "Refused
  sign-ins": the sign-ins refused per day over the chosen window, split by
  limit. The section's texts now come in the page's language.
- The first refusal of an email address in 15 minutes is written to the audit
  log as `auth.login.refused`, linked to the account the address belongs to,
  if there is one — like a failed sign-in, without the address or an IP.
  Further refusals in those 15 minutes add no entry.

A refused request gets the same `429` as before.
