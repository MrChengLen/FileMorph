#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Promote a registered user to the ``admin`` role.

Usage::

    python scripts/promote_admin.py <email>

Designed to be run inside the production container::

    docker compose exec <app-service> python scripts/promote_admin.py <email>

Once an admin exists, the cockpit can promote others. The first admin, and
the way back after the last admin was demoted, need this CLI on the server.
Keep that in mind when editing the user table.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

# Allow running from any working directory.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.db.accounts import live_user_by_email
from app.db.base import AsyncSessionLocal, engine
from app.db.models import RoleEnum


async def _promote(email: str) -> int:
    if AsyncSessionLocal is None or engine is None:
        print("DATABASE_URL is not configured; cannot connect.", file=sys.stderr)
        return 2

    async with AsyncSessionLocal() as session:
        # The address in any case. A deleted account kept for the tax
        # records is no account to promote, and it may share its address
        # with one signed up since: the lookup skips it.
        result = await session.execute(live_user_by_email(email))
        user = result.scalar_one_or_none()
        if user is None:
            print(f"No user with email {email!r} found.", file=sys.stderr)
            return 1

        # Named as registered: the address typed may differ in case.
        if user.role == RoleEnum.admin:
            print(f"{user.email} is already an admin (no change).")
            return 0

        previous = user.role.value
        user.role = RoleEnum.admin
        await session.commit()
        print(f"Promoted {user.email}: {previous} → admin")
        return 0


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: python scripts/promote_admin.py <email>", file=sys.stderr)
        return 64
    return asyncio.run(_promote(sys.argv[1].strip()))


if __name__ == "__main__":
    sys.exit(main())
