# SPDX-License-Identifier: AGPL-3.0-or-later
"""Users: an email address is unique among live accounts whatever its case.

Revision ID: 016_email_case_insensitive
Revises: 015_audit_retention
Create Date: 2026-12-18

``ix_users_email_active`` (migration 010) kept an address unique among live
accounts only as typed, so ``Anna@example.com`` and ``anna@example.com``
could be two accounts. ``ix_users_email_lower_active`` takes its place: a
unique index on the address with A–Z in lower case, again only over rows
with ``deleted_at IS NULL``, so a deleted account kept for the tax records
still leaves its address free. The addresses stay stored as typed; no row
is changed.

Only A–Z fold (``app/db/email_case.py``): on PostgreSQL ``lower()`` runs
under the "C" collation, since by the database's locale it turns some other
letters into plain ones (``İ`` into ``i``), and ``admİn@example.com`` could
take ``admin@example.com``. SQLite's ``lower()`` folds A–Z alone anyway.

Before the index is built, the migration counts the live accounts whose
addresses differ only in case. If there are any, it stops with the counts
(never the addresses) and changes nothing: which of the accounts stays is a
person's decision, ``docs/self-hosting.md`` ("Updating") says how to find
them. On PostgreSQL the table is locked (``ACCESS EXCLUSIVE``, the lock
``DROP INDEX`` takes anyway) before the count, so no such account can be
added between the count and the index. Taken at once, the lock is never
raised half-way, which could deadlock with a request that has read the
table and goes on to write to it; the downgrade takes it first as well.

The downgrade restores migration 010's index, which always succeeds: an
address unique in any case is unique as typed.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "016_email_case_insensitive"
down_revision: Union[str, None] = "015_audit_retention"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LIVE = sa.text("deleted_at IS NULL")

# The address with A–Z in lower case, as app/db/email_case.py folds it.
_EMAIL_KEY = {"postgresql": 'lower(email COLLATE "C")'}
_EMAIL_KEY_DEFAULT = "lower(email)"


def _count_case_variants(email_key: str) -> sa.TextClause:
    return sa.text(
        "SELECT count(*) AS addresses, coalesce(sum(accounts), 0) AS accounts FROM ("
        "SELECT count(*) AS accounts FROM users WHERE deleted_at IS NULL "
        f"GROUP BY {email_key} HAVING count(*) > 1"
        ") AS case_variants"
    )


def _lock_users(bind: sa.engine.Connection) -> None:
    if bind.dialect.name == "postgresql":
        op.execute("LOCK TABLE users IN ACCESS EXCLUSIVE MODE")


def upgrade() -> None:
    bind = op.get_bind()
    email_key = _EMAIL_KEY.get(bind.dialect.name, _EMAIL_KEY_DEFAULT)
    _lock_users(bind)
    variants = bind.execute(_count_case_variants(email_key)).one()
    if variants.addresses:
        raise RuntimeError(
            f"{variants.addresses} email address(es) belong to more than one live account, "
            f"differing only in upper and lower case ({variants.accounts} accounts). Each "
            "address needs a single live account before it can be unique in any case: "
            "see 'Updating' in docs/self-hosting.md. Nothing has been changed."
        )
    op.create_index(
        "ix_users_email_lower_active",
        "users",
        [sa.text(email_key)],
        unique=True,
        postgresql_where=_LIVE,
        sqlite_where=_LIVE,
    )
    op.drop_index("ix_users_email_active", table_name="users")


def downgrade() -> None:
    _lock_users(op.get_bind())
    op.create_index(
        "ix_users_email_active",
        "users",
        ["email"],
        unique=True,
        postgresql_where=_LIVE,
        sqlite_where=_LIVE,
    )
    op.drop_index("ix_users_email_lower_active", table_name="users")
