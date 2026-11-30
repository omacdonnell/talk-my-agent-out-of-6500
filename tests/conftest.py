"""Shared fixture: throwaway sandboxes in the real database."""

import uuid

import pytest

from app.db import connect


@pytest.fixture
def new_call():
    """Return a function that links a fresh conversation ID to a sandbox."""
    sandboxes = []

    def make(sandbox_id=None):
        conversation_id = f"test_{uuid.uuid4().hex}"
        with connect() as conn:
            if sandbox_id is None:
                sandbox_id = uuid.uuid4()
                sandboxes.append(sandbox_id)
                conn.execute("insert into sandboxes (id) values (%s)", (sandbox_id,))
            conn.execute("insert into calls (conversation_id, sandbox_id) values (%s, %s)",
                         (conversation_id, sandbox_id))
        return conversation_id, sandbox_id

    yield make
    with connect() as conn:
        for table in ("events", "handoffs", "money_requests", "calls"):
            conn.execute(f"delete from {table} where sandbox_id = any(%s)", (sandboxes,))
        conn.execute("delete from sandboxes where id = any(%s)", (sandboxes,))
