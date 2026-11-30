"""Access code for starting calls, so strangers can't use up the demo's credits.

It only controls who can start a call. It is not the supervisor password.
"""

import hmac
import os

from fastapi import HTTPException, Request

from app import limits

MIN_LENGTH = 8


def _normal(code: str) -> bytes:
    """Ignore capitals, spaces and dashes, so the code is easy to type."""
    return "".join(ch for ch in code.lower() if ch.isalnum()).encode()


def require_access_code(given: str | None, request: Request) -> None:
    expected = _normal(os.getenv("DEMO_ACCESS_CODE", ""))
    if not expected and not os.getenv("VERCEL"):
        return  # optional when running on your own computer
    if len(expected) < MIN_LENGTH:
        raise HTTPException(503, "Calls are closed: no access code is configured")
    # Every attempt counts, right or wrong, which makes guessing impractical.
    if not limits.take("access", limits.visitor_id(request), limits.ACCESS_RULES):
        raise HTTPException(429, "Too many access code attempts. Try again later.")
    if not hmac.compare_digest(_normal(given or ""), expected):
        raise HTTPException(403, "Wrong or missing access code")
