# SPDX-License-Identifier: AGPL-3.0-or-later
"""Upper and lower case in an email address: only A–Z fold.

An address names one account whatever the case of its letters A–Z
(``app/db/accounts.py``). Other letters stay as typed. PostgreSQL's plain
``lower()`` follows the C library, which turns some of them into plain
letters (``İ`` into ``i``): ``admİn@example.com`` would then take
``admin@example.com``, and a library update could change what the unique
index holds. Under the "C" collation ``lower()`` folds A–Z alone, as
SQLite's ``lower()`` does.

``email_key`` is that fold in SQL, ``fold_email`` the same in Python; the
tests hold the two to each other on SQLite and on PostgreSQL.
"""

import string
from typing import Any

from sqlalchemy import String
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.sql.compiler import SQLCompiler
from sqlalchemy.sql.functions import FunctionElement

_A_TO_Z_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


class email_key(FunctionElement[str]):
    """An address as accounts are told apart, in SQL: A–Z in lower case."""

    name = "email_key"
    type = String()
    inherit_cache = True


@compiles(email_key)
def _compile_email_key(element: email_key, compiler: SQLCompiler, **kw: Any) -> str:
    return f"lower({compiler.process(element.clauses, **kw)})"


@compiles(email_key, "postgresql")
def _compile_email_key_postgresql(element: email_key, compiler: SQLCompiler, **kw: Any) -> str:
    return f'lower({compiler.process(element.clauses, **kw)} COLLATE "C")'


def fold_email(address: str) -> str:
    """``address`` as ``email_key`` folds it: A–Z in lower case."""
    return address.translate(_A_TO_Z_LOWER)
