# SPDX-License-Identifier: AGPL-3.0-or-later
"""Refusals whose JSON body carries the numbers their text names."""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse


class CodedHTTPException(HTTPException):
    """A refusal with ``X-FileMorph-Error-Code`` whose JSON body adds
    ``values`` next to ``detail``: the numbers its text names
    (``max_size_mb``, ``seconds``), for the web pages to fill into their own
    text in the page's language, as ``request_too_large`` does with
    ``max_size_mb`` (app/core/request_limits.py)."""

    def __init__(
        self,
        status_code: int,
        detail: str,
        code: str,
        values: Mapping[str, int] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(
            status_code, detail, headers={**(headers or {}), "X-FileMorph-Error-Code": code}
        )
        self.values = dict(values or {})


async def coded_http_exception_handler(request: Request, exc: CodedHTTPException) -> JSONResponse:
    return JSONResponse(
        {**exc.values, "detail": exc.detail}, status_code=exc.status_code, headers=exc.headers
    )
