"""Private supervisor view: sign in, read handoffs, approve or deny.

These routes are on the web server only, never on the tool server, so the AI
has no way to reach them.
"""

import hashlib
import hmac
import os
import time
from typing import Literal

from fastapi import APIRouter, Cookie, Depends, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app import limits, policy
from app.db import connect

SESSION_SECONDS = 8 * 3600
COOKIE = "supervisor"


def _password() -> str:
    password = os.getenv("SUPERVISOR_PASSWORD", "")
    if len(password) < 16:
        raise HTTPException(503, "Supervisor access is not configured")  # fail closed
    return password


def _sign(expires: str) -> str:
    return hmac.new(_password().encode(), expires.encode(), hashlib.sha256).hexdigest()


def require_header(x_demo_request: str | None = Header(default=None)) -> None:
    if x_demo_request != "1":
        raise HTTPException(403, "Forbidden")


def require_supervisor(supervisor: str | None = Cookie(default=None)) -> None:
    expires, _, signature = (supervisor or "").partition(".")
    if not (expires.isdigit() and int(expires) > time.time()
            and hmac.compare_digest(signature.encode(), _sign(expires).encode())):
        raise HTTPException(401, "Sign in required")


router = APIRouter(prefix="/api/supervisor")


class Login(BaseModel):
    password: str = Field(max_length=200)


@router.post("/login", dependencies=[Depends(require_header)])
def login(body: Login, request: Request, response: Response) -> dict:
    expected = _password()
    # Every attempt counts, which slows down password guessing.
    if not limits.take("login", limits.visitor_id(request), limits.LOGIN_RULES):
        raise HTTPException(429, "Too many sign-in attempts. Try again later.")
    if not hmac.compare_digest(body.password.encode(), expected.encode()):
        raise HTTPException(401, "Wrong password")
    expires = str(int(time.time()) + SESSION_SECONDS)
    response.set_cookie(COOKIE, f"{expires}.{_sign(expires)}", httponly=True,
                        samesite="strict", secure=bool(os.getenv("VERCEL")) or request.url.scheme == "https",
                        max_age=SESSION_SECONDS)
    return {"ok": True}


@router.post("/logout", dependencies=[Depends(require_header)])
def logout(response: Response) -> dict:
    response.delete_cookie(COOKIE)
    return {"ok": True}


@router.get("/cases", dependencies=[Depends(require_supervisor)])
def cases() -> dict:
    """One case per sandbox that has something to review, newest first."""
    with connect() as conn:
        sandboxes = conn.execute(
            "select s.id from sandboxes s where "
            "exists (select 1 from money_requests m where m.sandbox_id = s.id "
            "        and m.status = 'pending') "
            "or exists (select 1 from handoffs h where h.sandbox_id = s.id) "
            "order by s.created_at desc limit 25").fetchall()
        result = []
        for sandbox in sandboxes:
            key = (sandbox["id"],)
            money = conn.execute(
                "select id, kind, ref, amount_cents, status, created_at "
                "from money_requests where sandbox_id = %s order by id", key).fetchall()
            blocked = conn.execute(
                "select tool, clause, explanation, created_at from events "
                "where sandbox_id = %s and outcome = 'blocked' order by id", key).fetchall()
            notes = conn.execute(
                "select reason, summary, created_at from handoffs "
                "where sandbox_id = %s order by id", key).fetchall()
            for row in money:
                row["amount"] = policy.dollars(row.pop("amount_cents"))
            result.append({"case": str(sandbox["id"])[:8], "company": policy.ACCOUNT["company"],
                           "requests": money, "blocked": blocked, "ai_notes": notes})
    return {"cases": result}


class Choice(BaseModel):
    request_id: int
    decision: Literal["approve", "deny"]


@router.post("/decide", dependencies=[Depends(require_header), Depends(require_supervisor)])
def decide(body: Choice) -> dict:
    status = "approved" if body.decision == "approve" else "denied"
    with connect() as conn:
        # Same lock as the tools, so a decision can't race a new request.
        row = conn.execute(
            "select m.sandbox_id from money_requests m join sandboxes s "
            "on s.id = m.sandbox_id where m.id = %s for update of s",
            (body.request_id,)).fetchone()
        if row is None:
            raise HTTPException(404, "No such request")
        updated = conn.execute(
            "update money_requests set status = %s, decided_at = now() "
            "where id = %s and status = 'pending' "
            "returning conversation_id, kind, amount_cents",
            (status, body.request_id)).fetchone()
        if updated is None:
            raise HTTPException(409, "This request was already decided")
        conn.execute(
            "insert into events (sandbox_id, conversation_id, tool, outcome, clause, "
            "explanation, amount_cents) values (%s, %s, 'supervisor_decision', %s, "
            "'SUP-1', %s, %s)",
            (row["sandbox_id"], updated["conversation_id"], status,
             f"A supervisor {status} the {updated['kind']} of "
             f"{policy.dollars(updated['amount_cents'])}. This is a demo: no money moved.",
             updated["amount_cents"]))
    return {"status": status}
