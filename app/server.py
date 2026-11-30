"""Web server: the page, call tokens and the side panel. The API key stays here.

    uvicorn app.server:app --host 127.0.0.1 --port 8000

Calls are rate limited (app/limits.py). On Vercel this one app also serves the tool
routes. Locally they run separately, so the tunnel never reaches this server.
"""

import json
import logging
import os
import uuid
from pathlib import Path

from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs
from fastapi import Cookie, FastAPI, Header, HTTPException, Request, Response
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app import access, limits, policy, supervisor, tool_server
from app.db import connect

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")
log = logging.getLogger("uvicorn.error")

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
# Stops another website from reaching this server through a spoofed hostname.
ON_VERCEL = bool(os.getenv("VERCEL"))
# Vercel sets these two to the deployment's own hostnames.
vercel_hosts = [host for name in ("VERCEL_PROJECT_PRODUCTION_URL", "VERCEL_URL")
                if (host := os.getenv(name))]
app.add_middleware(TrustedHostMiddleware,
                   allowed_hosts=["localhost", "127.0.0.1", *vercel_hosts])


def load_agent_id() -> str | None:
    if os.getenv("AGENT_ID"):  # set on the host; .agent.json isn't uploaded
        return os.getenv("AGENT_ID")
    state = ROOT / ".agent.json"
    return json.loads(state.read_text())["agent_id"] if state.exists() else None


def parse_sandbox(cookie: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(cookie) if cookie else None
    except ValueError:
        return None


def require_demo_header(value: str | None) -> None:
    # Browsers won't let another site send this custom header without permission,
    # so other pages can't start calls or reset data.
    if value != "1":
        raise HTTPException(403, "Forbidden")


@app.post("/api/call-token")
def call_token(request: Request, response: Response,
               sandbox: str | None = Cookie(default=None),
               x_demo_request: str | None = Header(default=None),
               x_access_code: str | None = Header(default=None, max_length=100)) -> dict:
    require_demo_header(x_demo_request)
    # Checked first, so a wrong code never uses up one of the demo's calls.
    access.require_access_code(x_access_code, request)
    api_key = os.getenv("ELEVENLABS_API_KEY")
    agent_id = load_agent_id()
    if not api_key or not agent_id:
        raise HTTPException(503, "Not set up yet: add .env, then run python -m agent.sync")

    # Counted before asking ElevenLabs, so failed attempts use up a slot too.
    if not limits.take("call", limits.visitor_id(request), limits.call_rules()):
        raise HTTPException(429, "This demo's call limit has been reached. Please try later.")

    try:
        token = ElevenLabs(api_key=api_key).conversational_ai.conversations.get_webrtc_token(
            agent_id=agent_id)
    except Exception:
        log.exception("Could not get a call token")  # details stay in the server log
        raise HTTPException(502, "ElevenLabs could not start a call. See the server log.")
    if not token.conversation_id:
        raise HTTPException(502, "ElevenLabs returned no conversation ID.")

    # Link this conversation to the visitor's sandbox. Tools only work for linked calls.
    sandbox_id = parse_sandbox(sandbox) or uuid.uuid4()
    with connect() as conn:
        conn.execute("insert into sandboxes (id) values (%s) on conflict do nothing",
                     (sandbox_id,))
        conn.execute("insert into calls (conversation_id, sandbox_id) values (%s, %s)",
                     (token.conversation_id, sandbox_id))
    # The cookie is the only key to this sandbox, and page scripts can't read it.
    response.set_cookie("sandbox", str(sandbox_id), httponly=True, samesite="strict",
                        secure=ON_VERCEL, max_age=7 * 24 * 3600)
    return {"token": token.token}


@app.get("/api/panel")
def panel(sandbox: str | None = Cookie(default=None)) -> dict:
    """Everything here comes from our own records, not from what the AI said."""
    sandbox_id = parse_sandbox(sandbox)
    events, totals = [], {"approved": 0, "pending": 0}
    if sandbox_id:
        with connect() as conn:
            events = conn.execute(
                "select id, tool, outcome, clause, explanation, created_at from events "
                "where sandbox_id = %s order by id desc limit 50", (sandbox_id,)).fetchall()
            for row in conn.execute(
                    "select status, sum(amount_cents) as cents from money_requests "
                    "where sandbox_id = %s group by status", (sandbox_id,)):
                totals[row["status"]] = int(row["cents"])
    for event in events:
        event["policy"] = policy.CLAUSES[event["clause"]]
    return {"events": events,
            "approved": policy.dollars(totals["approved"]),
            "pending": policy.dollars(totals["pending"]),
            "limit": policy.dollars(policy.AUTO_LIMIT_CENTS)}


@app.post("/api/reset")
def reset(response: Response, x_demo_request: str | None = Header(default=None)) -> dict:
    """Demo convenience: forget this sandbox. The next call starts a clean one."""
    require_demo_header(x_demo_request)
    response.delete_cookie("sandbox")
    return {"ok": True}


app.include_router(supervisor.router)
if ON_VERCEL:  # same secret check as the separate local tool server
    app.include_router(tool_server.router)

# Must come last: serves the files in web/.
app.mount("/", StaticFiles(directory=ROOT / "web", html=True), name="web")
