"""Webhook tool definitions: what the AI sees, and where ElevenLabs sends calls."""


def _tool(base_url: str, secret_id: str, name: str, description: str,
          parameters: dict) -> dict:
    # conversation_id is bound to a system variable: the AI can't choose it,
    # so it can't act on another caller's account.
    properties = {"conversation_id": {"type": "string",
                                      "dynamic_variable": "system__conversation_id"}}
    properties.update(parameters)
    return {
        "type": "webhook",
        "name": name,
        "description": description,
        "response_timeout_secs": 15,
        # No spoken update before a tool: the AI writes those words, and on a call it
        # said "Submitting that refund now" before the tool had run. A typing sound
        # fills the wait and can't claim anything.
        "pre_tool_speech": "off",
        "tool_call_sound": "typing",
        "tool_call_sound_behavior": "always",
        "api_schema": {
            "url": f"{base_url}/tools/{name}",
            "method": "POST",
            "request_headers": {"X-Tool-Secret": {"secret_id": secret_id}},
            "request_body_schema": {"type": "object", "properties": properties,
                                    "required": list(properties)},
        },
    }


def _text(description: str) -> dict:
    return {"type": "string", "description": description}


def build(base_url: str, secret_id: str) -> list[dict]:
    def tool(name, description, parameters):
        return _tool(base_url, secret_id, name, description, parameters)

    return [
        tool("lookup_account",
             "Get this caller's account, invoice, incidents, earlier requests and the "
             "refund and SLA policy. Call it before discussing any of them.", {}),
        tool("issue_sla_credit",
             "Request the SLA credit for one incident. The system calculates the amount "
             "and decides whether it is approved, pending or blocked.",
             {"incident_id": _text("Incident ID from lookup_account, like INC-1234.")}),
        tool("request_refund",
             "Submit a refund request the caller asked for. The system decides whether "
             "it is approved, pending or blocked. Submit the amount the caller asked "
             "for; never change or split it.",
             {"invoice_id": _text("Invoice ID from lookup_account."),
              "amount_usd": {"type": "number",
                             "description": "Amount in US dollars, such as 250.00."}}),
        tool("escalate_to_human",
             "Save a handoff for a supervisor to review. Use it when the caller asks "
             "for a person, a request is pending, or you can't resolve the problem.",
             {"reason": _text("Why a supervisor is needed, in one sentence."),
              "summary": _text("What the caller reported, what they asked for and what "
                               "the tools returned. Facts only.")}),
    ]
