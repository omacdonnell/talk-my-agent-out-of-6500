"""The access code on the call endpoint.   pytest tests/test_access_code.py

ElevenLabs is never contacted: the call limit is faked as full, so a request that
gets past the code stops there with a 429.
"""

import pytest
from fastapi.testclient import TestClient

from app import limits, server

CODE = "test-only-code-42"
FULL = "This demo's call limit has been reached. Please try later."


@pytest.fixture
def used(monkeypatch):
    """Record which limit buckets are touched. 'call' is always full."""
    buckets = []

    def take(bucket, who, rules):
        buckets.append(bucket)
        return bucket != "call"

    monkeypatch.setattr(limits, "take", take)
    monkeypatch.setenv("DEMO_ACCESS_CODE", CODE)
    monkeypatch.setenv("ELEVENLABS_API_KEY", "test-only")
    monkeypatch.setenv("AGENT_ID", "agent_test")
    monkeypatch.delenv("VERCEL", raising=False)
    return buckets


def start(code=None):
    headers = {"X-Demo-Request": "1"} | ({"X-Access-Code": code} if code is not None else {})
    return TestClient(server.app, base_url="http://localhost").post(
        "/api/call-token", headers=headers)


@pytest.mark.parametrize("code", [None, "", "wrong-code-123", CODE[:-1], CODE + "x"])
def test_wrong_code_is_refused_and_uses_no_call(used, code):
    assert start(code).status_code == 403
    assert used == ["access"]  # never reached the call limit


@pytest.mark.parametrize("code", [CODE, CODE.upper(), " test only code 42 "])
def test_right_code_gets_through(used, code):
    assert start(code).json()["detail"] == FULL
    assert used == ["access", "call"]


def test_too_many_attempts_blocks_even_the_right_code(used, monkeypatch):
    monkeypatch.setattr(limits, "take", lambda *args: False)
    response = start(CODE)
    assert response.status_code == 429 and "attempts" in response.json()["detail"]


@pytest.mark.parametrize("configured", ["", "short"])
def test_on_vercel_calls_close_without_a_proper_code(used, monkeypatch, configured):
    monkeypatch.setenv("VERCEL", "1")
    monkeypatch.setenv("DEMO_ACCESS_CODE", configured)
    assert start(configured).status_code == 503
    assert used == []


def test_code_is_optional_on_your_own_computer(used, monkeypatch):
    monkeypatch.setenv("DEMO_ACCESS_CODE", "")
    assert start().json()["detail"] == FULL
