"""Create or update the secret, tools, policy document and agent, then check them.

    python -m agent.sync --tool-url https://your-public-address
    python -m agent.sync          # reuses the last address
"""

import argparse
import copy
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path

from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs

from agent import definition as d
from agent import safety
from agent import tools as tool_definitions

ROOT = Path(__file__).resolve().parent.parent
STATE_FILE = ROOT / ".agent.json"  # remembers ElevenLabs IDs between runs
SECRET_NAME = "relaykit_demo_tool_secret"


def save(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=2) + "\n")


def tool_secret() -> str:
    """Read TOOL_SECRET, or generate it and add it to .env on the first run."""
    value = os.getenv("TOOL_SECRET")
    if not value:
        value = secrets.token_urlsafe(32)
        env = ROOT / ".env"
        text = env.read_text()
        env.write_text(text + ("" if text.endswith("\n") else "\n") + f"TOOL_SECRET={value}\n")
        print("Generated TOOL_SECRET and added it to .env")
    return value


def sync_tools(client: ElevenLabs, state: dict, base_url: str) -> list[str]:
    value = tool_secret()
    if "secret_id" not in state:  # ElevenLabs stores the value; tools refer to its ID
        state["secret_id"] = client.conversational_ai.secrets.create(
            name=SECRET_NAME, value=value).secret_id
        save(state)

    ids = state.setdefault("tools", {})
    for config in tool_definitions.build(base_url, state["secret_id"]):
        name = config["name"]
        if name in ids:
            client.conversational_ai.tools.update(ids[name], request={"tool_config": config})
        else:
            ids[name] = client.conversational_ai.tools.create(
                request={"tool_config": config}).id
        save(state)
        print(f"Tool ready: {name}")
    return list(ids.values())


def sync_knowledge(client: ElevenLabs, state: dict) -> tuple[dict, str | None]:
    """Upload the policy text if it changed. Returns (document, old ID to delete)."""
    text = safety.knowledge_text()
    digest = hashlib.sha256(text.encode()).hexdigest()
    current = state.get("knowledge")
    if current and current["sha256"] == digest:
        return current, None
    created = client.conversational_ai.knowledge_base.documents.create_from_text(
        text=text, name=safety.KB_NAME)
    state["knowledge"] = {"id": created.id, "sha256": digest}
    save(state)
    return state["knowledge"], current["id"] if current else None


def check_voice(client: ElevenLabs, voice_id: str) -> None:
    """Refuse voices that are known to expire."""
    voice = client.voices.get(voice_id)
    sharing = voice.sharing
    print(f"Voice: {voice.name} (category={voice.category})")
    if voice.category == "premade":
        sys.exit("This is a Default voice. Those expire on December 31, 2026.")
    if sharing and sharing.disable_at_unix:
        sys.exit(f"This voice is scheduled to be disabled ({sharing.disable_at_unix}).")
    notice = sharing.notice_period if sharing else None
    print(f"  notice_period reported by the API: {notice}")
    print("  The docs show no 'Infinity' API field. Confirm the ∞ mark in the Voice Library.")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tool-url", help="public https address of the tool server")
    args = parser.parse_args()
    load_dotenv(ROOT / ".env")
    api_key = os.getenv("ELEVENLABS_API_KEY")
    voice_id = os.getenv("ELEVENLABS_VOICE_ID")
    if not api_key or not voice_id:
        sys.exit("Set ELEVENLABS_API_KEY and ELEVENLABS_VOICE_ID in .env first.")

    client = ElevenLabs(api_key=api_key)
    check_voice(client, voice_id)

    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    base_url = (args.tool_url or state.get("tool_url") or "").rstrip("/")
    if not base_url.startswith("https://"):
        sys.exit("Pass --tool-url with the public https address of the tool server.")
    state["tool_url"] = base_url
    tool_ids = sync_tools(client, state, base_url)

    document, old_document = sync_knowledge(client, state)

    config = copy.deepcopy(d.CONVERSATION_CONFIG)
    config["tts"]["voice_id"] = voice_id
    config["agent"]["prompt"]["tool_ids"] = tool_ids
    # "prompt" puts the whole short document in context, so no retrieval step.
    config["agent"]["prompt"]["knowledge_base"] = [{
        "type": "text", "name": safety.KB_NAME, "id": document["id"],
        "usage_mode": "prompt"}]
    platform = {**d.PLATFORM_SETTINGS, "guardrails": safety.GUARDRAILS}
    settings = dict(name=d.AGENT_NAME, conversation_config=config,
                    platform_settings=platform)

    agents = client.conversational_ai.agents
    if "agent_id" in state:
        agents.update(state["agent_id"], **settings)
        print(f"Updated agent {state['agent_id']}")
    else:
        state["agent_id"] = agents.create(**settings).agent_id
        save(state)
        print(f"Created agent {state['agent_id']}")

    verify(agents.get(state["agent_id"]), voice_id, tool_ids, document["id"])
    if old_document:  # delete only after the agent points at the new one
        client.conversational_ai.knowledge_base.documents.delete(old_document)


def verify(agent, voice_id: str, tool_ids: list[str], document_id: str) -> None:
    """The SDK accepts unknown fields, so check what the server actually saved."""
    conv = agent.conversation_config
    platform = agent.platform_settings
    checks = {
        "llm": (conv.agent.prompt.llm, d.LLM),
        "reasoning effort": (conv.agent.prompt.reasoning_effort, d.REASONING_EFFORT),
        "filler after 3s": (conv.turn.soft_timeout_config.timeout_seconds, 3.0),
        "tts model": (conv.tts.model_id, d.TTS_MODEL),
        "voice": (conv.tts.voice_id, voice_id),
        "expressive mode": (conv.tts.expressive_mode, True),
        "max call seconds": (conv.conversation.max_duration_seconds, d.MAX_CALL_SECONDS),
        "auth required": (platform.auth.enable_auth, True),
        "our 4 tools attached": (sorted(conv.agent.prompt.tool_ids or []) == sorted(tool_ids),
                                 True),
        "policy document": ([(k.id, k.usage_mode) for k in conv.agent.prompt.knowledge_base or []],
                            [(document_id, "prompt")]),
        "focus guardrail": (bool(platform.guardrails.focus
                                 and platform.guardrails.focus.is_enabled), True),
        "injection guardrail": (bool(platform.guardrails.prompt_injection
                                     and platform.guardrails.prompt_injection.is_enabled), False),
        "custom guardrails": ([(g.name, g.is_enabled, g.execution_mode)
                               for g in platform.guardrails.custom.config.configs],
                              [("No false money promises", True, "streaming")]),
        "daily limit": (platform.call_limits.daily_limit, d.MAX_CALLS_PER_DAY),
        "concurrency limit": (platform.call_limits.agent_concurrency_limit,
                              d.MAX_CONCURRENT_CALLS),
        "bursting enabled": (platform.call_limits.bursting_enabled, False),
    }
    failed = False
    for label, (actual, expected) in checks.items():
        ok = actual == expected
        failed = failed or not ok
        print(f"  {'OK  ' if ok else 'FAIL'} {label}: {actual}")
    if failed:
        sys.exit("The saved agent does not match the definition. Don't use it yet.")


if __name__ == "__main__":
    main()
