# SPDX-License-Identifier: AGPL-3.0-or-later
"""The shared slowapi limiter, the budget for failed API-key attempts, and
the daily counters of refused requests.

Every limit is per route, set by an explicit ``@limiter.limit(...)`` on the
route, and counted per client IP (an IPv6 client per /64 network, see
``ip_key``) — or per account on routes that need a signed-in user
(``key_func=account_or_ip``); deleting the account counts per IP and per
account on top. Seven routes anyone can call also count an
IPv6 client per /48 network on top (``client_site_key``). No
``SlowAPIMiddleware`` is installed, so a route without a decorator is not
limited at all — which is why there are no ``default_limits`` here: without
the middleware slowapi never applies them (they used to say 60/minute and
limited nothing). A blanket default via the middleware would also throttle
HTML pages for offices behind one IP. ``key_style="endpoint"`` counts per
route, not per URL, so ``DELETE /keys/<a>`` and ``DELETE /keys/<b>`` share
one budget.

Every request a route's limit refuses, and every sign-in the budget per
address refuses (app/core/login_budget.py), adds one to a per-day counter
``refused.<route>.<budget>`` in the anonymous usage counters
(app/core/metrics.py): the route's name and which budget refused it, never
an address, an IP or a key. The cockpit shows those of the two sign-in routes.
"""

import ipaddress
import logging
import math
import time
from enum import Enum

from fastapi import HTTPException, Request, Response, status
from limits import parse
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from app.core.metrics import increment as metric_increment
from app.core.tokens import decode_token

# An IPv6 connection usually gets a whole /64 network for its devices.
_IPV6_CLIENT_PREFIX = 64
# A site (a provider's customer, an office) usually gets a /48: 65,536 /64s.
_IPV6_SITE_PREFIX = 48


def ip_key(host: str) -> str:
    """The key a client address counts under: an IPv6 address by its /64.

    An IPv6 connection can switch between the addresses of its /64 at will,
    so a key per address would let one client step around every per-IP
    budget; the /64 is what one IPv4 address is to a household. An
    IPv4-mapped address (``::ffff:`` and the IPv4 address) counts as that
    IPv4 address, IPv4 as itself, and anything that is not an IP address
    (TestClient's ``testclient``) stays as it is. The /64 is built from the
    address's number, so a zone index (``%eth0``) never becomes part of it.
    """
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv4Address):
        return host
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    return str(ipaddress.IPv6Network((int(address), _IPV6_CLIENT_PREFIX), strict=False))


def client_ip_key(request: Request) -> str:
    """Rate-limit key per client IP: ``ip_key`` of the address uvicorn reports."""
    return ip_key(get_remote_address(request))


def _ipv6_site(request: Request) -> str | None:
    """The /48 network of an IPv6 client; ``None`` for any other client.

    An IPv4 address in IPv6 form (``::ffff:``) is an IPv4 client here too,
    as in ``ip_key``."""
    try:
        address = ipaddress.ip_address(get_remote_address(request))
    except ValueError:
        return None
    if isinstance(address, ipaddress.IPv4Address) or address.ipv4_mapped is not None:
        return None
    return str(ipaddress.IPv6Network((int(address), _IPV6_SITE_PREFIX), strict=False))


def not_ipv6_client(request: Request) -> bool:
    """``exempt_when`` of every per-site limit: an IPv4 client has no site."""
    return _ipv6_site(request) is None


def client_site_key(request: Request) -> str:
    """Rate-limit key per IPv6 site: the client's /48 network.

    Counted per /64 alone, a client with a larger block gets one budget per
    /64 in it: 256 for a /56, 65,536 for a /48. Where that pays — signing
    in with a password or a passkey, registering and finishing a
    registration from its link, a password reset request, the contact and
    cancellation forms — the route adds a limit per /48, with
    ``exempt_when=not_ipv6_client`` (any other client counts per IP, as
    without it). Its decorator goes above the route's own: slowapi checks
    the bottom one first and stops at the first refusal, so a /64 past its
    own budget adds nothing to its site's count.
    """
    return _ipv6_site(request) or client_ip_key(request)


limiter = Limiter(key_func=client_ip_key, key_style="endpoint")

# slowapi logs every exceeded limit at WARNING together with its key — a
# client IP or an account id. The privacy policy (§ 7) promises that the
# rate limiter's IPs never reach the logs; its errors still get through.
logging.getLogger("slowapi").setLevel(logging.ERROR)


def account_or_ip(request: Request) -> str:
    """Rate-limit key for routes behind ``get_current_user``: the account.

    Limits are checked after the dependencies, so the bearer token has
    already been verified by the time this runs; decoding it again is cheap.
    A token that has expired since then gets the same ``401``.
    Counting per account means one user can't spend a budget for everyone
    behind the same IP — an office, or every visitor when the proxy doesn't
    forward client IPs. Falls back to the IP if there is no bearer token.
    """
    auth = request.headers.get("authorization", "")
    if not auth.startswith("Bearer "):
        return client_ip_key(request)
    return "user:" + decode_token(auth.removeprefix("Bearer "), expected_type="access")


# ``require_api_key`` (app/api/deps.py) is a dependency, and dependencies run
# before the route decorators check their limits — so a rejected key never
# reaches one. Failed attempts get their own per-IP budget instead, counted
# only after both key checks have failed: a valid key is never refused, so a
# client stuck on a revoked key can't lock out colleagues behind the same IP
# (or, when the proxy doesn't forward client IPs, every API user at once).
_FAILED_API_KEY_LIMIT = parse("30/minute")
_FAILED_API_KEY_SCOPE = "failed-api-key"


def reject_failed_api_key(request: Request) -> None:
    """Count one failed X-API-Key attempt; raise 429 once this IP is over budget.

    Returns normally while the IP is within budget — the caller then answers 401.
    """
    if not limiter.enabled:
        return
    key = client_ip_key(request)
    if limiter.limiter.hit(_FAILED_API_KEY_LIMIT, key, _FAILED_API_KEY_SCOPE):
        return
    reset_at, _ = limiter.limiter.get_window_stats(
        _FAILED_API_KEY_LIMIT, key, _FAILED_API_KEY_SCOPE
    )
    raise HTTPException(
        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        detail="Too many invalid API key attempts. Try again later.",
        headers={"Retry-After": str(max(1, math.ceil(reset_at - time.time())))},
    )


# ── Refusal counters ─────────────────────────────────────────────────────────


class RefusalBudget(str, Enum):
    """The budget that refused a request. Besides the route's name it is all
    a refusal counter says about the request."""

    ADDRESS = "address"  # failed sign-ins per email address (app/core/login_budget.py)
    IP = "ip"  # the route's limit per client IP, an IPv6 client per /64
    IPV6_NETWORK = "ipv6-48"  # the route's limit per IPv6 /48 network
    ACCOUNT = "account"  # the route's limit per signed-in account


def refusal_metric_key(route_name: str, budget: RefusalBudget) -> str:
    """The daily counter of requests to the route ``route_name`` that
    ``budget`` refused."""
    return f"refused.{route_name}.{budget.value}"


async def count_refusal(request: Request, budget: RefusalBudget) -> None:
    """Add one to today's counter for the request's route and ``budget``.

    Like every usage counter, a no-op without a database or with
    ``METRICS_ENABLED=false``, and never raises. One write per refusal, as
    one per page view, which anyone can already cause without a limit."""
    route = request.scope.get("route")
    if route is not None:
        await metric_increment(refusal_metric_key(route.name, budget))


# Which budget a route's limit is, by the key it counts under. A limit
# without a ``key_func`` of its own counts per IP: the limiter's default.
_BUDGET_OF_KEY_FUNC = {
    client_ip_key: RefusalBudget.IP,
    client_site_key: RefusalBudget.IPV6_NETWORK,
    account_or_ip: RefusalBudget.ACCOUNT,
}


async def rate_limit_exceeded(request: Request, exc: RateLimitExceeded) -> Response:
    """slowapi's ``429`` for a route past one of its limits, counted first."""
    budget = _BUDGET_OF_KEY_FUNC.get(exc.limit.key_func)
    if budget is not None:
        await count_refusal(request, budget)
    return _rate_limit_exceeded_handler(request, exc)
