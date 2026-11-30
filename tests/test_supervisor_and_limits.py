"""Supervisor access, decisions and public limits.

pytest tests/test_supervisor_and_limits.py
"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import actions, limits, server
from app.db import connect

PASSWORD = "test-only-supervisor-password"
HEADERS = {"X-Demo-Request": "1"}


@pytest.fixture(autouse=True)
def environment(monkeypatch):
    monkeypatch.setenv("SUPERVISOR_PASSWORD", PASSWORD)
    # Don't let tests use up (or be blocked by) the real sign-in limit.
    monkeypatch.setattr(limits, "take", lambda *args: True)


@pytest.fixture
def web():
    return TestClient(server.app, base_url="http://localhost")


def sign_in(web, password=PASSWORD):
    return web.post("/api/supervisor/login", json={"password": password}, headers=HEADERS)


def pending_refund(call, sandbox):
    assert actions.request_refund(call, "INV-1101", 6500)["outcome"] == "pending"
    with connect() as conn:
        return conn.execute("select id from money_requests where sandbox_id = %s",
                            (sandbox,)).fetchone()["id"]


def status_of(request_id):
    with connect() as conn:
        return conn.execute("select status from money_requests where id = %s",
                            (request_id,)).fetchone()["status"]


def decide(web, request_id, decision, headers=HEADERS):
    return web.post("/api/supervisor/decide",
                    json={"request_id": request_id, "decision": decision}, headers=headers)


def test_cannot_read_or_decide_without_signing_in(web, new_call):
    request_id = pending_refund(*new_call())
    assert web.get("/api/supervisor/cases").status_code == 401
    assert decide(web, request_id, "approve").status_code == 401
    assert status_of(request_id) == "pending"


def test_wrong_password_and_forged_cookie_fail(web):
    assert sign_in(web, "wrong").status_code == 401
    web.cookies.set("supervisor", "9999999999.forged")
    assert web.get("/api/supervisor/cases").status_code == 401


def test_missing_password_setting_fails_closed(web, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_PASSWORD", "")
    assert sign_in(web, "").status_code == 503


def test_cross_site_style_request_without_header_is_refused(web, new_call):
    request_id = pending_refund(*new_call())
    sign_in(web)
    assert decide(web, request_id, "approve", headers={}).status_code == 403
    assert status_of(request_id) == "pending"


@pytest.mark.parametrize("decision, status", [("approve", "approved"), ("deny", "denied")])
def test_decision_is_recorded_once(web, new_call, decision, status):
    call, sandbox = new_call()
    request_id = pending_refund(call, sandbox)
    assert sign_in(web).status_code == 200
    assert decide(web, request_id, decision).json() == {"status": status}
    assert decide(web, request_id, "approve").status_code == 409
    assert status_of(request_id) == status
    # The caller's side sees the result.
    assert actions.lookup_account(call)["requests_so_far"][0]["status"] == status


def test_denied_refund_still_counts_toward_the_cap(web, new_call):
    call, sandbox = new_call()
    request_id = pending_refund(call, sandbox)
    sign_in(web)
    decide(web, request_id, "deny")
    assert actions.request_refund(call, "INV-1088", 400)["outcome"] == "pending"


def test_old_call_ids_stop_working(new_call):
    call, _ = new_call()
    with connect() as conn:
        conn.execute("update calls set created_at = now() - interval '1 hour' "
                     "where conversation_id = %s", (call,))
    with pytest.raises(actions.UnknownCall):
        actions.lookup_account(call)


def test_tool_calls_per_conversation_are_capped(new_call, monkeypatch):
    monkeypatch.setattr(actions, "MAX_TOOL_CALLS", 3)
    call, _ = new_call()
    for _ in range(3):
        actions.lookup_account(call)
    with pytest.raises(actions.TooManyToolCalls):
        actions.lookup_account(call)


# ---- the rate limiter itself (uses the real function, in a throwaway bucket) ----
REAL_TAKE = limits.take


@pytest.fixture
def bucket():
    name = f"test_{uuid.uuid4().hex}"
    yield name
    with connect() as conn:
        conn.execute("delete from rate_events where bucket = %s", (name,))


def test_per_visitor_and_overall_limits(bucket):
    rules = ([(2, timedelta(minutes=10))], [(3, timedelta(days=1))])
    assert [REAL_TAKE(bucket, "a", rules) for _ in range(3)] == [True, True, False]
    assert REAL_TAKE(bucket, "b", rules) is True    # another visitor still has room
    assert REAL_TAKE(bucket, "c", rules) is False   # but the whole demo is now full


def test_simultaneous_requests_cannot_beat_the_rate_limit(bucket):
    rules = ([], [(2, timedelta(days=1))])
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda i: REAL_TAKE(bucket, str(i), rules), range(6)))
    assert results.count(True) == 2, results


def test_call_endpoint_refuses_when_over_limit(web, monkeypatch):
    monkeypatch.setenv("DEMO_ACCESS_CODE", "")
    monkeypatch.setattr(limits, "take", lambda *args: False)
    assert web.post("/api/call-token", headers=HEADERS).status_code == 429
