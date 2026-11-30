"""What each tool does: lock, read history, apply policy, save, log."""

from app import policy as p
from app.db import connect

CALL_LIFETIME_MINUTES = 15  # calls end after 3 minutes; this leaves room to connect
MAX_TOOL_CALLS = 20         # per call, so a looping or manipulated AI can't flood us


class UnknownCall(Exception):
    """The conversation ID wasn't issued by our server, or the call is too old."""


class TooManyToolCalls(Exception):
    pass


def _lock_sandbox(conn, conversation_id: str):
    """Find the call's sandbox and lock it until this transaction ends.

    The lock is why two requests arriving together can't both read the same old
    total and both be approved: the second one waits for the first to finish.
    """
    row = conn.execute(
        "select s.id from calls c join sandboxes s on s.id = c.sandbox_id "
        "where c.conversation_id = %s "
        "and c.created_at > now() - make_interval(mins => %s) for update of s",
        (conversation_id, CALL_LIFETIME_MINUTES)).fetchone()
    if row is None:
        raise UnknownCall()
    used = conn.execute("select count(*) as n from events where conversation_id = %s "
                        "and tool <> 'supervisor_decision'", (conversation_id,)).fetchone()
    if used["n"] >= MAX_TOOL_CALLS:
        raise TooManyToolCalls()
    return row["id"]


def _history(conn, sandbox_id) -> list[dict]:
    return conn.execute(
        "select kind, ref, amount_cents, status from money_requests "
        "where sandbox_id = %s and created_at > now() - make_interval(days => %s) "
        "order by id", (sandbox_id, p.WINDOW_DAYS)).fetchall()


def _log(conn, sandbox_id, conversation_id, tool, d: p.Decision) -> dict:
    conn.execute(
        "insert into events (sandbox_id, conversation_id, tool, outcome, clause, "
        "explanation, amount_cents) values (%s, %s, %s, %s, %s, %s, %s)",
        (sandbox_id, conversation_id, tool, d.outcome, d.clause, d.explanation,
         d.amount_cents))
    # This is what the AI receives as the tool result.
    return {"outcome": d.outcome, "policy_clause": d.clause, "explanation": d.for_agent}


def _money(conversation_id: str, tool: str, kind: str, ref: str, decide) -> dict:
    with connect() as conn:
        sandbox_id = _lock_sandbox(conn, conversation_id)
        decision = decide(_history(conn, sandbox_id))
        if decision.outcome in ("approved", "pending"):
            conn.execute(
                "insert into money_requests (sandbox_id, conversation_id, kind, ref, "
                "amount_cents, status) values (%s, %s, %s, %s, %s, %s)",
                (sandbox_id, conversation_id, kind, ref, decision.amount_cents,
                 decision.outcome))
        return _log(conn, sandbox_id, conversation_id, tool, decision)


def issue_sla_credit(conversation_id: str, incident_id: str) -> dict:
    incident_id = incident_id.strip().upper()
    return _money(conversation_id, "issue_sla_credit", "credit", incident_id,
                  lambda history: p.decide_credit(incident_id, history))


def request_refund(conversation_id: str, invoice_id: str, amount_usd: float) -> dict:
    invoice_id = invoice_id.strip().upper()
    cents = p.to_cents(amount_usd)
    return _money(conversation_id, "request_refund", "refund", invoice_id,
                  lambda history: p.decide_refund(invoice_id, cents, history))


def lookup_account(conversation_id: str) -> dict:
    with connect() as conn:
        sandbox_id = _lock_sandbox(conn, conversation_id)
        history = _history(conn, sandbox_id)
        result = _log(conn, sandbox_id, conversation_id, "lookup_account", p.Decision(
            "info", "ACC-1", "Looked up the account linked to this call."))
    return result | {
        "company": p.ACCOUNT["company"],
        "plan": p.ACCOUNT["plan"],
        "monthly_fee": p.dollars(p.ACCOUNT["monthly_fee_cents"]),
        "invoices": [
            {"invoice_id": key, "description": value["description"],
             "paid": p.dollars(value["paid_cents"]),
             "billing_records_show_duplicate_of": value["duplicate_of"]}
            for key, value in p.INVOICES.items()],
        "incidents": [{"incident_id": key, **value} for key, value in p.INCIDENTS.items()],
        "requests_so_far": [
            {"type": r["kind"], "for": r["ref"], "status": r["status"],
             "amount": p.dollars(r["amount_cents"])} for r in history],
    }  # the policy isn't repeated here: the AI already has the policy document


def escalate_to_human(conversation_id: str, reason: str, summary: str) -> dict:
    with connect() as conn:
        sandbox_id = _lock_sandbox(conn, conversation_id)
        conn.execute(
            "insert into handoffs (conversation_id, sandbox_id, reason, summary) "
            "values (%s, %s, %s, %s)",
            (conversation_id, sandbox_id, reason, summary))
        return _log(conn, sandbox_id, conversation_id, "escalate_to_human", p.Decision(
            "info", "ESC-1",
            "A handoff was saved for supervisor review. Nobody joins this call, and "
            "no response time is promised."))
