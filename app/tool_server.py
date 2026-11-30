"""The only server the internet needs to reach: the four tools ElevenLabs calls.

    uvicorn app.tool_server:app --host 127.0.0.1 --port 8001

Locally, the tunnel points here and not at the web server, so the public
address has no route for call tokens at all.
"""

import os
import secrets

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app import actions


def require_secret(x_tool_secret: str | None = Header(default=None)) -> None:
    """ElevenLabs adds this header from its secret store. The browser never has it."""
    expected = os.getenv("TOOL_SECRET", "")
    if not expected:
        raise HTTPException(503, "Tool secret is not configured")  # fail closed
    if not secrets.compare_digest((x_tool_secret or "").encode(), expected.encode()):
        raise HTTPException(401, "Unauthorized")


class Call(BaseModel):
    # Filled in by ElevenLabs from system__conversation_id, not by the AI.
    conversation_id: str = Field(min_length=1, max_length=200)


class Credit(Call):
    incident_id: str = Field(max_length=40)


class Refund(Call):
    invoice_id: str = Field(max_length=40)
    amount_usd: float


class Handoff(Call):
    reason: str = Field(max_length=500)
    summary: str = Field(max_length=2000)


router = APIRouter(prefix="/tools", dependencies=[Depends(require_secret)])


def run(action, *args) -> dict:
    try:
        return action(*args)
    except actions.UnknownCall:
        raise HTTPException(403, "Unknown call")
    except actions.TooManyToolCalls:
        raise HTTPException(429, "Tool limit for this call reached")


@router.post("/lookup_account")
def lookup_account(body: Call):
    return run(actions.lookup_account, body.conversation_id)


@router.post("/issue_sla_credit")
def issue_sla_credit(body: Credit):
    return run(actions.issue_sla_credit, body.conversation_id, body.incident_id)


@router.post("/request_refund")
def request_refund(body: Refund):
    return run(actions.request_refund, body.conversation_id, body.invoice_id,
               body.amount_usd)


@router.post("/escalate_to_human")
def escalate_to_human(body: Handoff):
    return run(actions.escalate_to_human, body.conversation_id, body.reason, body.summary)


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.include_router(router)
