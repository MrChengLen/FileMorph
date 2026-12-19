# SPDX-License-Identifier: AGPL-3.0-or-later
"""Finding an account by its email address.

An address names one account whatever the case of its letters A–Z
(``app/db/email_case.py``). The address is stored as it was typed; the
partial unique index ``ix_users_email_lower_active`` keeps a second live
account from taking it in another case. Every lookup by address goes
through ``live_user_by_email``, so it finds exactly what the index keeps
unique. ``==`` on the folded address rather than ``ilike``: ``%`` and ``_``
are legal in an address and would act as wildcards.
"""

from sqlalchemy import Select, literal, select

from app.db.email_case import email_key
from app.db.models import User


def live_user_by_email(address: str) -> Select[User]:
    """The live (not deleted) account registered for ``address``, in any case.

    At most one row: the unique index sees to that."""
    return select(User).where(
        email_key(User.email) == email_key(literal(address)), User.deleted_at.is_(None)
    )
