"""List English library voices with a long notice period (read-only).

    python -m agent.voices

A long notice period is not proof of an Infinity voice. Confirm the ∞ mark in
the Voice Library before putting a voice ID in .env.
"""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv
from elevenlabs.client import ElevenLabs


def main() -> None:
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    api_key = os.getenv("ELEVENLABS_API_KEY")
    if not api_key:
        sys.exit("Set ELEVENLABS_API_KEY in .env first.")

    result = ElevenLabs(api_key=api_key).voices.get_shared(
        page_size=15,
        language="en",
        search=" ".join(sys.argv[1:]) or None,
        min_notice_period_days=730,
        include_custom_rates=False,
        include_live_moderated=False,  # these don't work with agents
        sort="usage_character_count_1y",
    )
    for v in result.voices:
        print(f"{v.voice_id}  notice_period={v.notice_period}  "
              f"{v.category}  {v.gender}  {v.name}")


if __name__ == "__main__":
    main()
