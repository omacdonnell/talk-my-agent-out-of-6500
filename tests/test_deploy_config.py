"""What changes when the app runs on Vercel.   pytest tests/test_deploy_config.py"""

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Runs in a fresh process, because the app reads these settings when it's imported.
CHECK = """
from fastapi.testclient import TestClient
from app.server import app
good = TestClient(app, base_url="https://demo.example.test")
print(good.get("/").status_code,
      TestClient(app, base_url="https://evil.example.test").get("/").status_code,
      good.post("/tools/lookup_account", json={"conversation_id": "x"}).status_code,
      good.get("/api/supervisor/cases").status_code)
"""


def run(**extra):
    env = {k: v for k, v in os.environ.items() if not k.startswith("VERCEL")}
    env |= {"TOOL_SECRET": "test-only", "SUPERVISOR_PASSWORD": "test-only-password-123"}
    result = subprocess.run([sys.executable, "-c", CHECK], cwd=ROOT, env=env | extra,
                            capture_output=True, text=True, check=True)
    return result.stdout.split()


def test_on_vercel_only_its_hostname_works_and_tools_need_the_secret():
    on_vercel = run(VERCEL="1", VERCEL_PROJECT_PRODUCTION_URL="demo.example.test")
    assert on_vercel == ["200", "400", "401", "401"]


def test_locally_an_outside_hostname_is_refused():
    assert run()[0] == "400"
