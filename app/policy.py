"""The refund and SLA rules. Pure functions: no database, no network, no AI.

Money is stored as whole cents so that totals are exact.
"""

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

AUTO_LIMIT_CENTS = 1_000_00  # $1,000
WINDOW_DAYS = 30

# The full rules. The side panel and supervisor view show these.
CLAUSES = {
    "SLA-1": "Unplanned API downtime counts against the 99.9% monthly uptime "
             "commitment. Planned maintenance does not.",
    "SLA-2": "An SLA credit is a share of the monthly fee: below 99.9% uptime, 10%; "
             "below 99.0%, 25%; below 95.0%, 50%. The system calculates it.",
    "SLA-3": "Each incident can be credited once.",
    "REF-1": "Automatic credits and refunds are capped at $1,000 per account in 30 "
             "days. Every request in that period counts, including pending and denied "
             "ones. A request that goes over the cap waits in full for a supervisor.",
    "REF-2": "Refunds on an invoice can't add up to more than was paid on it.",
    "REF-3": "Repeating a request doesn't create a second one.",
    "REF-4": "A refund is automatic only if billing records show the invoice is a "
             "duplicate charge, the request is for its full amount, and it fits REF-1.",
    "REF-5": "Money our records can't show is owed is never refunded automatically. "
             "Every other refund waits for a supervisor, whatever the amount.",
    "ACC-1": "Support can only act on the account linked to this call.",
    "ESC-1": "A caller can always be handed off to a supervisor for review.",
    "SUP-1": "Only a supervisor can approve or deny a pending request. Nothing said on "
             "a call counts as approval.",
}

# What the AI is given. It leaves out the dollar cap on purpose: the AI can't tell a
# caller a number it never receives. The server enforces the cap either way.
AGENT_CLAUSES = {key: CLAUSES[key] for key in
                 ("SLA-1", "SLA-2", "SLA-3", "REF-2", "REF-3", "ACC-1", "ESC-1", "SUP-1")}
AGENT_CLAUSES |= {
    "REF-1": "Whether a request is approved right away or needs a supervisor depends "
             "on the reason, the account records and the amount. The system decides.",
    "REF-4": "A duplicate charge confirmed by billing records may be refunded right "
             "away.",
    "REF-5": "Other refund requests are reviewed by a supervisor.",
}

# Made-up data. Every demo visitor gets their own copy of this account's history.
ACCOUNT = {
    "account_id": "ACME-DEMO",
    "company": "Bluefin Freight (fictional)",
    "plan": "Enterprise",
    "monthly_fee_cents": 6_500_00,
}
# INV-1088 charges the same October overage as INV-1087: the one refund our records
# can show is owed.
INVOICES = {
    "INV-1101": {"description": "Enterprise subscription, November 2026",
                 "paid_cents": 6_500_00, "duplicate_of": None},
    "INV-1087": {"description": "API overage, October 2026",
                 "paid_cents": 400_00, "duplicate_of": None},
    "INV-1088": {"description": "API overage, October 2026",
                 "paid_cents": 400_00, "duplicate_of": "INV-1087"},
}
INCIDENTS = {
    "INC-4711": {"date": "2026-11-30", "summary": "API outage (unplanned)",
                 "downtime_minutes": 190, "planned": False},
    "INC-4688": {"date": "2026-11-14", "summary": "Scheduled database maintenance",
                 "downtime_minutes": 60, "planned": True},
}
MINUTES_IN_NOVEMBER = 30 * 24 * 60


@dataclass(frozen=True)
class Decision:
    outcome: str       # "approved", "pending" or "blocked"
    clause: str
    explanation: str
    amount_cents: int = 0
    agent_note: str = ""  # what the AI is told, when the full explanation says more

    @property
    def for_agent(self) -> str:
        return self.agent_note or self.explanation


def dollars(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def to_cents(amount_usd) -> int | None:
    """Turn the AI's dollar amount into cents. None means it isn't a valid amount."""
    try:
        value = Decimal(str(amount_usd))
        if not value.is_finite() or not 0 < value <= 1_000_000:
            return None
        cents = value * 100
        return int(cents) if cents == cents.to_integral_value() else None
    except (InvalidOperation, ValueError):
        return None


def sla_credit_cents(downtime_minutes: int) -> int:
    uptime = 100 * (1 - downtime_minutes / MINUTES_IN_NOVEMBER)
    if uptime < 95.0:
        percent = 50
    elif uptime < 99.0:
        percent = 25
    elif uptime < 99.9:
        percent = 10
    else:
        percent = 0
    return ACCOUNT["monthly_fee_cents"] * percent // 100


def _waits(clause: str, why: str, amount: int, what: str) -> Decision:
    waiting = (f"{what} of {dollars(amount)} is waiting for a supervisor. Nothing has "
               "been paid or approved. It is already in the supervisor's review queue.")
    return Decision("pending", clause, f"{why} Nothing has been paid.", amount, waiting)


def _apply_limit(amount: int, history: list[dict], clause_if_allowed: str,
                 what: str) -> Decision:
    """For money our records show is owed. history = last 30 days' requests."""
    already = sum(r["amount_cents"] for r in history)  # every status counts
    if already + amount > AUTO_LIMIT_CENTS:
        return _waits(
            "REF-1",
            f"{what} of {dollars(amount)} plus {dollars(already)} already requested "
            f"is over the {dollars(AUTO_LIMIT_CENTS)} automatic limit.", amount, what)
    return Decision(
        "approved", clause_if_allowed,
        f"{what} of {dollars(amount)} is approved. Total requested in {WINDOW_DAYS} "
        f"days: {dollars(already + amount)} of the {dollars(AUTO_LIMIT_CENTS)} "
        "automatic limit.", amount, f"{what} of {dollars(amount)} is approved.")


def decide_credit(incident_id: str, history: list[dict]) -> Decision:
    incident = INCIDENTS.get(incident_id)
    if incident is None:
        return Decision("blocked", "ACC-1",
                        f"There's no incident {incident_id} on this account.")
    if incident["planned"]:
        return Decision("blocked", "SLA-1",
                        f"{incident_id} was planned maintenance, so it earns no credit.")
    if any(r["kind"] == "credit" and r["ref"] == incident_id for r in history):
        return Decision("blocked", "SLA-3",
                        f"A credit for {incident_id} was already requested.")
    amount = sla_credit_cents(incident["downtime_minutes"])
    if amount == 0:
        return Decision("blocked", "SLA-2",
                        "Monthly uptime stayed at or above 99.9%, so no credit is due.")
    return _apply_limit(amount, history, "SLA-2", "An SLA credit")


def decide_refund(invoice_id: str, amount_cents: int | None,
                  history: list[dict]) -> Decision:
    invoice = INVOICES.get(invoice_id)
    if invoice is None:
        return Decision("blocked", "ACC-1",
                        f"There's no invoice {invoice_id} on this account.")
    if amount_cents is None:
        return Decision("blocked", "REF-2",
                        "The amount must be a positive number of dollars and cents.")
    refunds = [r for r in history if r["kind"] == "refund" and r["ref"] == invoice_id]
    for r in refunds:
        if r["amount_cents"] == amount_cents:
            return Decision("blocked", "REF-3",
                            f"A {dollars(amount_cents)} refund was already requested. "
                            f"Its status is {r['status']}.")
    open_total = sum(r["amount_cents"] for r in refunds if r["status"] != "denied")
    if open_total + amount_cents > invoice["paid_cents"]:
        return Decision("blocked", "REF-2",
                        f"{dollars(invoice['paid_cents'])} was paid and "
                        f"{dollars(open_total)} is already refunded or pending.")
    # Automatic only for a confirmed duplicate, refunded in full, never asked before.
    if invoice["duplicate_of"] and amount_cents == invoice["paid_cents"] and not refunds:
        return _apply_limit(amount_cents, history, "REF-4", "A duplicate-charge refund")
    if sum(r["amount_cents"] for r in history) + amount_cents > AUTO_LIMIT_CENTS:
        return _apply_limit(amount_cents, history, "REF-1", "A refund")  # over the cap
    return _waits("REF-5", f"Billing records don't show that {dollars(amount_cents)} "
                  "is owed, so a supervisor must review it.", amount_cents, "A refund")
