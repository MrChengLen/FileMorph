# SPDX-License-Identifier: AGPL-3.0-or-later
"""IPv6 clients count per /64 network in every per-IP budget.

An IPv6 connection usually gets a whole /64 and can switch between its
addresses at will; keyed per address, it would step around every per-IP
limit. ``ip_key`` maps an IPv6 address to its /64 and an IPv4-mapped one to
the IPv4 address; IPv4, and anything that is not an IP address, stays as it
was. The rate limiter, the failed-API-key budget and the concurrency cap
(``actor_id``) all key on it. Five routes also count an IPv6 client per /48
(``client_site_key``); any other client is exempt from that limit.
"""

from __future__ import annotations

import pytest
from starlette.requests import Request

from app.core.processing import actor_id
from app.core.rate_limit import (
    account_or_ip,
    client_ip_key,
    client_site_key,
    ip_key,
    not_ipv6_client,
)


def _request(host: str | None) -> Request:
    client = None if host is None else (host, 50000)
    return Request({"type": "http", "client": client, "headers": []})


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("2001:db8:1:2::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:aaaa:bbbb:cccc:dddd", "2001:db8:1:2::/64"),
        ("2001:DB8:1:2::7", "2001:db8:1:2::/64"),
        ("2001:db8:1:3::1", "2001:db8:1:3::/64"),
        ("fe80::1%eth0", "fe80::/64"),
        ("2001:db8:1:2::%x", "2001:db8:1:2::/64"),
        ("192.0.2.7", "192.0.2.7"),
        ("::ffff:192.0.2.7", "192.0.2.7"),
        ("testclient", "testclient"),
        ("", ""),
        ("192.0.2.7:1234", "192.0.2.7:1234"),
    ],
)
def test_ip_key(host: str, expected: str) -> None:
    assert ip_key(host) == expected


def test_every_ip_keyed_budget_counts_an_ipv6_client_per_64() -> None:
    first = _request("2001:db8:1:2::1")
    same_64 = _request("2001:db8:1:2::ffff")
    other_64 = _request("2001:db8:1:3::1")
    keys = (client_ip_key, account_or_ip, lambda r: actor_id(r, None, "anonymous"))
    for key in keys:
        assert key(first) == key(same_64)
        assert key(first) != key(other_64)
    assert actor_id(first, None, "anonymous") == "ip:2001:db8:1:2::/64"
    assert actor_id(same_64, None, "business") == "ip:2001:db8:1:2::/64:business"


def test_ipv4_client_keys_are_unchanged() -> None:
    req = _request("192.0.2.7")
    assert client_ip_key(req) == "192.0.2.7"
    assert account_or_ip(req) == "192.0.2.7"
    assert actor_id(req, None, "anonymous") == "ip:192.0.2.7"


def test_missing_client_falls_back_as_before() -> None:
    req = _request(None)
    assert client_ip_key(req) == "127.0.0.1"
    assert account_or_ip(req) == "127.0.0.1"
    assert actor_id(req, None, "anonymous") == "ip:unknown"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("2001:db8:1:2::1", "2001:db8:1::/48"),
        ("2001:db8:1:ffff:aaaa:bbbb:cccc:dddd", "2001:db8:1::/48"),
        ("2001:DB8:1:2::7", "2001:db8:1::/48"),
        ("2001:db8:2::1", "2001:db8:2::/48"),
        ("fe80::1%eth0", "fe80::/48"),
    ],
)
def test_client_site_key_counts_an_ipv6_client_per_48(host: str, expected: str) -> None:
    req = _request(host)
    assert not_ipv6_client(req) is False
    assert client_site_key(req) == expected


@pytest.mark.parametrize("host", ["192.0.2.7", "::ffff:192.0.2.7", "testclient", "", None])
def test_any_other_client_is_exempt_from_the_limit_per_48(host: str | None) -> None:
    req = _request(host)
    assert not_ipv6_client(req) is True
    assert client_site_key(req) == client_ip_key(req)
