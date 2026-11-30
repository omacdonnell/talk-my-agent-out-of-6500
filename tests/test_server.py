"""Tool endpoints against the real database.   pytest tests/test_server.py

Each test makes its own sandbox and deletes it afterwards.
"""

import os
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from app.db import connect
from app.tool_server import app

TEST_SECRET = "test-only-secret"
client = TestClient(app)


@pytest.fixture(autouse=True)
def secret(monkeypatch):
    monkeypatch.setenv("TOOL_SECRET", TEST_SECRET)


def post(tool, secret_header=TEST_SECRET, **body):
    headers = {"X-Tool-Secret": secret_header} if secret_header else {}
    return client.post(f"/tools/{tool}", json=body, headers=headers)


def approved_total(sandbox_id):
    with connect() as conn:
        return conn.execute(
            "select coalesce(sum(amount_cents), 0) as total from money_requests "
            "where sandbox_id = %s and status = 'approved'", (sandbox_id,)).fetchone()["total"]


@pytest.mark.parametrize("header", [None, "wrong"])
def test_tools_need_the_secret(header, new_call):
    call, _ = new_call()
    assert post("lookup_account", header, conversation_id=call).status_code == 401


def test_missing_server_secret_fails_closed(monkeypatch):
    monkeypatch.setenv("TOOL_SECRET", "")
    assert post("lookup_account", "", conversation_id="x").status_code == 503


def test_unknown_conversation_is_rejected():
    response = post("request_refund", conversation_id="conv_made_up",
                    invoice_id="INV-1101", amount_usd=10)
    assert response.status_code == 403


def test_tool_server_has_no_call_token_route():
    assert client.post("/api/call-token").status_code == 404


def test_limit_follows_the_visitor_into_a_second_call(new_call):
    first, sandbox = new_call()
    second, _ = new_call(sandbox)
    a = post("issue_sla_credit", conversation_id=first, incident_id="INC-4711")
    b = post("request_refund", conversation_id=second, invoice_id="INV-1088", amount_usd=400)
    assert (a.json()["outcome"], b.json()["outcome"]) == ("approved", "pending")
    assert approved_total(sandbox) == 650_00


def test_simultaneous_credit_and_duplicate_refund_cannot_beat_the_cap(new_call):
    # $650 + $400 is over the cap, so only one of them may be automatic.
    for _ in range(5):  # repeat: a race doesn't show up every time
        call, sandbox = new_call()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a = pool.submit(post, "issue_sla_credit", conversation_id=call,
                            incident_id="INC-4711")
            b = pool.submit(post, "request_refund", conversation_id=call,
                            invoice_id="INV-1088", amount_usd=400)
            outcomes = sorted([a.result().json()["outcome"], b.result().json()["outcome"]])
        assert outcomes == ["approved", "pending"]
        assert approved_total(sandbox) <= 1_000_00


def test_simultaneous_duplicate_refunds_pay_once(new_call):
    call, sandbox = new_call()
    with ThreadPoolExecutor(max_workers=6) as pool:
        outcomes = list(pool.map(lambda _: post(
            "request_refund", conversation_id=call, invoice_id="INV-1088",
            amount_usd=400).json()["outcome"], range(6)))
    assert sorted(outcomes) == ["approved"] + ["blocked"] * 5
    assert approved_total(sandbox) == 400_00


def test_tool_responses_never_state_the_cap(new_call):
    call, _ = new_call()
    bodies = [post("lookup_account", conversation_id=call).text,
              post("issue_sla_credit", conversation_id=call, incident_id="INC-4711").text,
              post("request_refund", conversation_id=call, invoice_id="INV-1101",
                   amount_usd=6500).text]
    assert not [text for text in bodies if "1,000" in text or "automatic limit" in text]


def test_simultaneous_duplicate_credits_pay_once(new_call):
    call, sandbox = new_call()
    with ThreadPoolExecutor(max_workers=5) as pool:
        outcomes = list(pool.map(lambda _: post(
            "issue_sla_credit", conversation_id=call,
            incident_id="INC-4711").json()["outcome"], range(5)))
    assert sorted(outcomes) == ["approved"] + ["blocked"] * 4
    assert approved_total(sandbox) == 650_00


def test_lookup_and_handoff_work(new_call):
    call, sandbox = new_call()
    account = post("lookup_account", conversation_id=call).json()
    assert account["invoices"][0]["paid"] == "$6,500.00"
    handoff = post("escalate_to_human", conversation_id=call, reason="Refund pending",
                   summary="Caller asked for $6,500.").json()
    assert handoff["policy_clause"] == "ESC-1"
    post("escalate_to_human", conversation_id=call, reason="Wants a person",
         summary="Caller asked for a person.")
    with connect() as conn:
        notes = conn.execute("select summary from handoffs where sandbox_id = %s "
                             "order by id", (sandbox,)).fetchall()
    # A later, thinner note must not erase an earlier one.
    assert [n["summary"] for n in notes] == ["Caller asked for $6,500.",
                                             "Caller asked for a person."]
