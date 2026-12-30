# SPDX-License-Identifier: AGPL-3.0-or-later
"""Audit entries and usage counters have a connection pool of their own.

A sign-in, for one, still holds its connection while its audit entry is
written in a second session. With one pool for both, enough sign-ins at once
would wait for each other. ``app/db/base.py`` reads ``DATABASE_URL`` when it is
imported, so the check runs in a process of its own, on a SQLite file.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent

# Takes connections from the requests' pool until it gives out no more, then
# writes one audit entry and one count.
_WRITE_WHILE_THE_POOL_IS_EMPTY = """
import asyncio, json
from sqlalchemy import func, select
import app.db.models as models
from app.core import audit, metrics
from app.db import base

async def main():
    async with base.engine.begin() as connection:
        await connection.run_sync(base.Base.metadata.create_all)
    held = []
    try:
        while True:
            held.append(await asyncio.wait_for(base.engine.connect(), 0.5))
    except TimeoutError:
        pass
    await asyncio.wait_for(audit.record_event("auth.login.success"), 10)
    await asyncio.wait_for(metrics.increment("registrations"), 10)
    counts = [
        await held[0].scalar(select(func.count()).select_from(table))
        for table in (models.AuditEvent, models.DailyMetric)
    ]
    print(json.dumps({"held": len(held), "written": counts}))

asyncio.run(main())
"""


def test_audit_entries_and_counters_need_no_connection_of_the_requests(tmp_path):
    database = (tmp_path / "accounts.db").as_posix()
    run = subprocess.run(
        [sys.executable, "-c", _WRITE_WHILE_THE_POOL_IS_EMPTY],
        cwd=_ROOT,
        env={**os.environ, "DATABASE_URL": f"sqlite+aiosqlite:///{database}"},
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )

    assert run.returncode == 0, run.stderr
    result = json.loads(run.stdout.splitlines()[-1])
    assert result["held"] > 1
    assert result["written"] == [1, 1]
