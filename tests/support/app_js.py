# SPDX-License-Identifier: AGPL-3.0-or-later
"""The text app.js shows for each code the server sends.

app.js words a refusal by its code (``X-FileMorph-Error-Code``, a batch file's
``error_code``): its table ``ERROR_TEXTS`` names a key of window.FM_I18N per
code. ``errorText`` has a branch of its own for a code whose text depends on
more than the code (output_cap_exceeded, request_too_large).
"""

from __future__ import annotations

import re


def error_texts(js: str) -> dict[str, str]:
    """The key of a text per code in ``ERROR_TEXTS``; empty for a script without it."""
    table = re.search(r"const ERROR_TEXTS = \{(.*?)\};", js, re.S)
    return dict(re.findall(r"(\w+): '(\w+)',", table.group(1))) if table else {}
