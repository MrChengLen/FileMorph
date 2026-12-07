### Security — account emails: at most ten a day to one address

Registering sends a verification email to whatever address is typed in,
and "Forgot password" a reset link to any address with an account. Their
limits counted per IP address — "Forgot password" 3 a minute, with no daily
cap — and a new verification email counted per account, so none of them
bounded how often one address got mail, and a free account deleted and
registered again started a new count. The three now share a budget per
address: at most 10 emails in the 24 hours from the first. Spellings of one
inbox count as one address (upper and lower case, a `+tag`, and for Gmail
the dots and `googlemail.com`). Past the budget, registering is refused
(`429`) before an account is created, a new verification email is refused
(`429`), and "Forgot password" gives its usual answer but sends no email,
so it still doesn't tell whether the address has an account. The sign-up
page then says to try again in a minute — or tomorrow, if the address has
already had several emails today; the "Forgot password" page gives the same
hint below its answer. The confirmation of an account deletion
is always sent and does not count. The server counts a keyed checksum of
the address in memory, never the address itself; the privacy policy (§ 7)
says so.
