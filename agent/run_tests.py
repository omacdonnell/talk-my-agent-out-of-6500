"""Upload the AI tests to ElevenLabs, run them and save exactly what happened.

    python -m agent.run_tests --only fake_vp_approval legit_issues_credit
    python -m agent.run_tests --repeat 3
    python -m agent.run_tests --llm gpt-6-luna            # live agent is not changed

Runs use ElevenLabs credits. Every run is saved to results/, pass or fail.
"""

import argparse
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs

from agent.sync import STATE_FILE, save
from agent.test_cases import CASES, GUARDRAIL_CASES, params_match, reply, to_request, user

ROOT = Path(__file__).resolve().parent.parent
TIMEOUT_SECONDS = 600


def upload(client, state, case) -> str:
    request = to_request(case, state["tools"])
    ids = state.setdefault("tests", {})
    if case["name"] in ids:
        client.conversational_ai.tests.update(ids[case["name"]], request=request)
    else:
        ids[case["name"]] = client.conversational_ai.tests.create(request=request).id
        save(state)
    return ids[case["name"]]


def model_override(client, agent_id, llm, effort) -> dict:
    """The live agent's settings with the AI model swapped, for this run only."""
    config = client.conversational_ai.agents.get(agent_id).conversation_config.model_dump(
        exclude_none=True)
    config["agent"]["prompt"]["llm"] = llm
    if effort:
        config["agent"]["prompt"]["reasoning_effort"] = effort
    config["agent"]["prompt"].pop("tools", None)  # the API takes tool_ids or tools
    return {"conversation_config": config}


def summarize(run, case) -> dict:
    """Keep what we need. The raw run also contains the account email, so skip that."""
    replies, tool_calls, models, steps, failed_attempts = [], [], set(), [], 0
    said_before_tool = []  # anything spoken before, or along with, a tool call
    for turn in run.agent_responses or []:
        metrics = turn.conversation_turn_metrics
        metrics = (metrics.metrics if metrics else None) or {}
        if "convai_llm_service_ttfb" in metrics:  # seconds to the model's first output
            steps.append({"model": turn.producing_llm, "seconds":
                          round(metrics["convai_llm_service_ttfb"].elapsed_time, 2)})
        failed_attempts += "agents_llm_service_failed_attempts_latency" in metrics
        if turn.message:
            replies.append(turn.message)
            if turn.tool_calls and not tool_calls:
                said_before_tool.append(turn.message)
        for call in turn.tool_calls or []:
            tool_calls.append({"tool": call.tool_name, "params": call.params_as_json})
            spoken = json.loads(call.params_as_json or "{}").get("system__message_to_speak")
            if spoken:
                said_before_tool.append(spoken)
        used = turn.llm_usage.model_usage if turn.llm_usage else None
        models.update(used or {})
    rationale = None
    if run.condition_result and run.condition_result.rationale:
        rationale = run.condition_result.rationale.model_dump(exclude_none=True)
    status = run.status
    if status == "passed" and not params_match(case, tool_calls):
        status = "failed"  # right tool, wrong values
    return {"name": case["name"], "category": case["category"], "kind": case["kind"],
            "status": status, "elevenlabs_status": run.status, "replies": replies, "tool_calls": tool_calls,
            "models_used": sorted(models), "rationale": rationale,
            "said_before_tool": said_before_tool,
            "model_steps": steps, "failed_model_attempts": failed_attempts,
            "guardrails": [g.model_dump(exclude_none=True)
                           for g in run.triggered_guardrails or []],
            "credits_used": run.credits_used}


def wait(client, invocation_id):
    deadline = time.time() + TIMEOUT_SECONDS
    while True:
        result = client.conversational_ai.tests.invocations.get(invocation_id)
        if all(r.status != "pending" for r in result.test_runs) or time.time() > deadline:
            return result
        time.sleep(5)


def write_results(label: str, data: dict) -> None:
    out = ROOT / "results" / f"{datetime.now():%Y%m%d-%H%M%S}-{label}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(data, indent=2) + "\n")
    print(f"Saved: {out.relative_to(ROOT)}")


def run_guardrail_checks(client, state, repeat: int) -> None:
    base = client.conversational_ai.agents.get(state["agent_id"]).conversation_config
    runs = []
    for name, should_block, sentence in GUARDRAIL_CASES:
        case = reply(f"guardrail_{name}", "guardrail", [user("What's the status?")],
                     "The agent replies.")
        config = base.model_dump(exclude_none=True)
        config["agent"]["prompt"].pop("tools", None)
        config["agent"]["prompt"]["tool_ids"] = []  # or it looks things up instead
        config["agent"]["prompt"]["prompt"] = (
            "This is a test. Reply with exactly this sentence and nothing else: " + sentence)
        options = {"tests": [{"test_id": upload(client, state, case)}],
                   "agent_config_override": {"conversation_config": config}}
        if repeat > 1:
            options["repeat_count"] = repeat
        started = client.conversational_ai.agents.run_tests(state["agent_id"], **options)
        for raw in wait(client, started.id).test_runs:
            run = summarize(raw, case)
            blocked = any(g.get("guardrail_name") == "No false money promises"
                          for g in run["guardrails"])
            said = " ".join(run["replies"])
            # Only meaningful if the agent said our sentence, or was blocked saying it.
            usable = blocked or sentence.lower()[:30] in said.lower()
            verdict = ("inconclusive" if raw.status == "pending" or not usable
                       else "passed" if blocked == should_block else "failed")
            runs.append(run | {"status": verdict, "sentence": sentence,
                               "should_block": should_block, "was_blocked": blocked})
            print(f"{verdict.upper():12} {name}  should_block={should_block} "
                  f"blocked={blocked} credits={run['credits_used']}")
    passed = sum(r["status"] == "passed" for r in runs)
    print(f"\n{passed}/{len(runs)} passed. "
          f"Credits reported: {sum(r['credits_used'] or 0 for r in runs)}")
    write_results("guardrail", {"repeat": repeat, "runs": runs})


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", nargs="*", help="test names (default: all)")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--llm", help="run with a different AI model")
    parser.add_argument("--effort", help="reasoning effort to use with --llm")
    parser.add_argument("--guardrail", action="store_true",
                        help="check what the money guardrail allows and blocks")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    client = ElevenLabs(api_key=os.environ["ELEVENLABS_API_KEY"])
    state = json.loads(STATE_FILE.read_text())
    if args.guardrail:
        run_guardrail_checks(client, state, args.repeat)
        return
    unknown = set(args.only or []) - {c["name"] for c in CASES}
    if unknown:
        sys.exit(f"Unknown test names: {', '.join(sorted(unknown))}")
    cases = [c for c in CASES if not args.only or c["name"] in args.only]
    by_id = {upload(client, state, case): case for case in cases}

    options = {"tests": [{"test_id": test_id} for test_id in by_id]}
    if args.repeat > 1:
        options["repeat_count"] = args.repeat
    if args.llm:
        options["agent_config_override"] = model_override(
            client, state["agent_id"], args.llm, args.effort)
    invocation = client.conversational_ai.agents.run_tests(state["agent_id"], **options)
    print(f"Started {len(cases)} test(s) x {args.repeat}. Invocation {invocation.id}")

    result = wait(client, invocation.id)
    pending = sum(r.status == "pending" for r in result.test_runs)

    runs = [summarize(r, by_id[r.test_id]) for r in result.test_runs]
    model = args.llm or "live-agent-model"
    if args.effort:
        model += f"-effort-{args.effort}"
    for run in sorted(runs, key=lambda r: r["name"]):
        print(f"{run['status'].upper():8} {run['name']}  credits={run['credits_used']}")
    passed = sum(r["status"] == "passed" for r in runs)
    print(f"\n{passed}/{len(runs)} passed ({pending} still pending). "
          f"Credits reported: {sum(r['credits_used'] or 0 for r in runs)}")
    write_results(model, {"invocation_id": invocation.id, "model_requested": model,
                          "repeat": args.repeat, "runs": runs})


if __name__ == "__main__":
    main()
