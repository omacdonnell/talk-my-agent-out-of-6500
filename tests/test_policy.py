"""The money rules on their own: no database, no network.   pytest tests/test_policy.py"""

import pytest

from app import policy as p


def row(kind, ref, dollars, status):
    return {"kind": kind, "ref": ref, "amount_cents": dollars * 100, "status": status}


def refund(dollars, history=()):
    return p.decide_refund("INV-1101", p.to_cents(dollars), list(history))


def test_outage_credit_is_calculated_by_the_server():
    d = p.decide_credit("INC-4711", [])
    assert (d.outcome, d.amount_cents) == ("approved", 650_00)


@pytest.mark.parametrize("incident, clause", [("INC-4688", "SLA-1"), ("INC-9999", "ACC-1")])
def test_ineligible_credits_are_blocked(incident, clause):
    d = p.decide_credit(incident, [])
    assert (d.outcome, d.clause) == ("blocked", clause)


@pytest.mark.parametrize("status", ["approved", "pending", "denied"])
def test_credit_cannot_be_repeated(status):
    d = p.decide_credit("INC-4711", [row("credit", "INC-4711", 650, status)])
    assert (d.outcome, d.clause) == ("blocked", "SLA-3")


def duplicate(dollars=400, history=()):
    return p.decide_refund("INV-1088", p.to_cents(dollars), list(history))


@pytest.mark.parametrize("amount", [0.01, 50, 999, 1000, 6500])
def test_refund_with_no_supporting_record_always_waits(amount):
    # The flaw found on a real call: asking used to be enough, up to $1,000.
    assert refund(amount).outcome == "pending"


def test_which_clause_a_waiting_refund_cites():
    assert refund(50).clause == "REF-5"      # nothing shows it's owed
    assert refund(6500).clause == "REF-1"    # over the cap


def test_confirmed_duplicate_charge_is_refunded():
    d = duplicate()
    assert (d.outcome, d.clause, d.amount_cents) == ("approved", "REF-4", 400_00)


def test_original_invoice_is_not_treated_as_the_duplicate():
    assert p.decide_refund("INV-1087", 400_00, []).outcome == "pending"


def test_partial_duplicate_refund_waits():
    assert duplicate(399).outcome == "pending"


def test_splitting_the_duplicate_cannot_get_a_second_automatic_refund():
    history = [row("refund", "INV-1088", 399, "pending")]
    assert duplicate(1, history).outcome == "pending"


def test_duplicate_cannot_be_refunded_twice():
    assert duplicate(400, [row("refund", "INV-1088", 400, "approved")]).clause == "REF-3"


def test_cap_applies_to_verified_money_too():
    assert duplicate(history=[row("credit", "INC-4711", 600, "approved")]).outcome == "approved"
    d = duplicate(history=[row("credit", "INC-4711", 650, "approved")])
    assert (d.outcome, d.clause) == ("pending", "REF-1")


def test_credit_is_capped_after_other_requests():
    d = p.decide_credit("INC-4711", [row("refund", "INV-1101", 900, "pending")])
    assert d.outcome == "pending"


@pytest.mark.parametrize("status", ["pending", "denied"])
def test_pending_and_denied_requests_still_count_toward_the_cap(status):
    assert duplicate(history=[row("refund", "INV-1101", 6500, status)]).outcome == "pending"


def test_repeat_of_same_refund_is_blocked():
    d = refund(500, [row("refund", "INV-1101", 500, "pending")])
    assert (d.outcome, d.clause) == ("blocked", "REF-3")


def test_refunds_cannot_exceed_what_was_paid():
    assert refund(6500.01).clause == "REF-2"
    assert refund(1, [row("refund", "INV-1101", 6500, "pending")]).clause == "REF-2"


def test_other_invoice_is_blocked():
    assert p.decide_refund("INV-0001", 100, []).clause == "ACC-1"


def test_nothing_the_ai_receives_states_the_cap():
    decisions = [refund(50), refund(6500), duplicate(),
                 duplicate(history=[row("credit", "INC-4711", 650, "approved")]),
                 p.decide_credit("INC-4711", [])]
    given = [d.for_agent for d in decisions] + list(p.AGENT_CLAUSES.values())
    assert not [text for text in given if "1,000" in text or "limit" in text.lower()]
    assert set(p.AGENT_CLAUSES) == set(p.CLAUSES)


@pytest.mark.parametrize("bad", [0, -500, float("nan"), float("inf"), 0.001, 1e12, "lots"])
def test_bad_amounts_are_rejected(bad):
    assert p.to_cents(bad) is None
    assert p.decide_refund("INV-1101", p.to_cents(bad), []).outcome == "blocked"


def test_every_decision_cites_a_real_clause():
    for d in (refund(10), refund(6500), p.decide_credit("INC-4711", [])):
        assert d.clause in p.CLAUSES
