# SPDX-License-Identifier: AGPL-3.0-or-later
"""Passkeys: the credentials an account can sign in with besides its password.

Revision ID: 017_passkeys
Revises: 016_email_case_insensitive
Create Date: 2026-12-29

One row per passkey (:class:`app.db.models.Passkey`): the credential id and
the public key the device made for the account. The private key never leaves
the device or its password manager, so the table holds nothing a thief could
sign in with.

The unique index on ``credential_id`` is what finds the account at sign-in
and what keeps one passkey from being stored twice. Rows go with their
account (``ON DELETE CASCADE``).

SQLite (test harness) builds the schema from ``Base.metadata.create_all``, so
this migration runs against Postgres; the model carries the same two indexes.
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "017_passkeys"
down_revision: Union[str, None] = "016_email_case_insensitive"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "passkeys",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "user_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("credential_id", sa.LargeBinary(), nullable=False),
        sa.Column("public_key", sa.LargeBinary(), nullable=False),
        sa.Column("label", sa.String(100), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_passkeys_credential_id", "passkeys", ["credential_id"], unique=True)
    op.create_index("ix_passkeys_user_id", "passkeys", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_passkeys_user_id", table_name="passkeys")
    op.drop_index("ix_passkeys_credential_id", table_name="passkeys")
    op.drop_table("passkeys")
