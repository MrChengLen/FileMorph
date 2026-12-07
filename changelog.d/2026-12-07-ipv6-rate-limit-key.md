### Security — rate limits count an IPv6 client per /64 network

An IPv6 connection usually gets a whole /64 network and can switch between
its addresses at will. The limits counted per client IP address, so a client
that changed its address inside its /64 started a fresh budget each time and
could step around every one of them, the 5 logins a minute included. An IPv6
client now counts per /64 network:

- in every limit counted per IP (the rows marked "IP" in the rate-limit table
  of `docs/api-reference.md`), in the separate budget for failed `X-API-Key`
  attempts, and in the cap on simultaneous requests of a client without an
  account;
- IPv4 clients count as before, and an IPv4 address in IPv6 form (`::ffff:`
  and the IPv4 address) counts as that IPv4 address.

People sharing one IPv6 connection now share one budget, as they already did
behind one IPv4 address. On a self-hosted instance inside an organization's
own IPv6 network, that is every device in one /64 segment; `docs/self-hosting.md`
(Restrict to internal network only) says what to do if that is too tight.
