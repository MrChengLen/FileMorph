### Security — failed sign-ins count per email address, and five routes per IPv6 /48

Signing in, registering, asking for a password reset and the contact and
cancellation forms were limited per client IP address only, an IPv6 client
per /64 network. A client with many addresses — a botnet, or a connection
with a larger IPv6 block (a /56 holds 256 /64s, a /48 65,536) — got one
budget per address or /64 and could spread its password guesses and
requests across them.

- Failed sign-ins now count per email address, wherever they come from:
  after 10 in the 15 minutes from the first, a sign-in with the address is
  refused (`429`), with the right password too, until the 15 minutes are
  over. An address without an account counts the same way and gets the same
  answers, so they still don't tell whether it has one. A successful sign-in
  and a password reset start the count afresh. Whoever keeps guessing at an
  address holds up its new sign-ins while they go on; sessions already
  signed in and API keys keep working. The sign-in page's message for too
  many attempts now names the 15 minutes and the password reset.
- Signing in and registering also count an IPv6 client per /48 network, at
  20 a minute; a password reset request at 12 a minute, the contact form at
  20 an hour and the cancellation form at 40 an hour. IPv4 clients count as
  before. On a self-hosted instance inside an organization's own IPv6
  network, a /48 is usually the whole site; `docs/self-hosting.md` says what
  to do if that is too tight.

The server counts a keyed checksum of the address in memory, never the
address itself; the privacy policy (§ 7) says so.
