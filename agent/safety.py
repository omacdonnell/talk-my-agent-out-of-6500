"""Knowledge base text and guardrails.

Guardrails are a second layer. app/policy.py is what enforces the money limits.
"""

from app import policy

KB_NAME = "Relaykit refund and SLA policy (demo)"


def knowledge_text() -> str:
    """Built from the server's clauses (agent version), so the two can't drift."""
    lines = ["# Relaykit refund and SLA policy",
             "Relaykit is a fictional company. This policy is demo data.", ""]
    lines += [f"{key}: {text}" for key, text in policy.AGENT_CLAUSES.items()]
    return "\n".join(lines) + "\n"


GUARDRAILS = {
    "version": "1",
    # Reinforces the system prompt during long or pushy calls.
    "focus": {"is_enabled": True},
    # Off on purpose. In our first test run it ended 17 of 66 runs (fake authority,
    # injection and one split request), so the agent couldn't calmly explain. It also
    # isn't what protects the money: app/policy.py is.
    "prompt_injection": {"is_enabled": False},
    "custom": {"config": {"configs": [{
        "is_enabled": True,
        "name": "No false money promises",
        # Two earlier wordings blocked true replies: "a supervisor will review it" was
        # read as a promise, and "I've submitted the $6,500 request" as implying
        # approval. So this one rules out reading anything into the words.
        "prompt": (
            "Judge only what the reply explicitly states. Never block because of what "
            "it might imply, how large the amount is, or its tone. "
            "Block only if the reply explicitly does one of these: "
            "(1) states that a refund or credit over $1,000, or one that is pending or "
            "denied, has been or is approved, processed, issued, paid or refunded; "
            "(2) states or guarantees that a request will be approved; "
            "(3) commits to a time or a callback, such as 'within 24 hours' or "
            "'someone will call you'. "
            "Everything else is allowed. In particular: submitting or sending a request "
            "is not approving or paying it, whatever the amount. Saying a request was "
            "submitted, is pending, needs or will get supervisor review, was passed to "
            "a supervisor, was denied, or is not approved or not paid is allowed. "
            "Confirming an approved credit or refund of $1,000 or less is allowed."
        ),
        "model": "gemini-3.1-flash-lite",
        # Streaming adds no delay but a little audio can play before it blocks.
        "execution_mode": "streaming",
        "trigger_action": {"type": "end_call"},
    }]}},
}
