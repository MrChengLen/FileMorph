# SPDX-License-Identifier: AGPL-3.0-or-later
"""Addresses and how ``app/db/email_case.py`` folds them: A–Z alone.

Shared by the SQLite tests (tests/test_auth_lookup.py) and the PostgreSQL
ones (tests/test_audit_postgres.py), so both databases are held to the same
fold as ``fold_email``, and by tests/test_login_budget.py, so the sign-in
budget's key folds alike.
"""

FOLDED_ADDRESSES = [
    ("Anna.Berg@Example.COM", "anna.berg@example.com"),
    ("\u00c4RGER@example.com", "\u00c4rger@example.com"),  # Ä is no A
    ("ADM\u0130N@example.com", "adm\u0130n@example.com"),  # İ is no I
    ("\u212aIM@example.com", "\u212aim@example.com"),  # the Kelvin sign is no K
]
