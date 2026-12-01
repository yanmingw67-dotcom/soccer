#!/usr/bin/env python3
"""Check the mounted pilot credential from a new Agent container against DeepSeek /models."""

import hashlib
import hmac
import json
import os
import secrets
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "secrets" / "p3-live"
FILES = ("runtime.env", "agent-settings.env", "model.env")
MODEL_KEY = "FRA_P3_MODEL_KEY"

CHECK = """
import hashlib
import hmac
import httpx
import json
import os
import socket
import sys
from datetime import UTC, datetime
from time import perf_counter, sleep

checks = json.load(sys.stdin)
secret = os.environ.get("FRA_P3_MODEL_KEY", "")
start = perf_counter()
record = {
    "endpoint": "https://api.deepseek.com/models", "method": "GET",
    "observed_at": datetime.now(UTC).isoformat(),
    "fresh_container_credential_match": hmac.compare_digest(
        hmac.new(bytes.fromhex(checks["nonce"]), secret.encode(), hashlib.sha256).hexdigest(),
        checks["proof"],
    ),
    "model": "deepseek-flash", "model_listed": False, "http_status": None,
}

if record["fresh_container_credential_match"] and os.environ.get("FRA_DB_USER") == "fra_agent":
    try:
        deadline = perf_counter() + 10
        while True:
            try:
                with socket.create_connection(("p3-egress", 8890), timeout=1):
                    break
            except OSError:
                if perf_counter() >= deadline:
                    raise
                sleep(0.25)
        with httpx.Client(timeout=15, follow_redirects=False, trust_env=False,
                         proxy="http://p3-egress:8890") as client, client.stream(
            "GET", record["endpoint"], headers={"Authorization": "Bearer " + secret},
        ) as response:
            record["http_status"] = response.status_code
            if response.status_code == 200:
                data = bytearray()
                for chunk in response.iter_bytes():
                    if len(data) + len(chunk) > 65536:
                        raise ValueError
                    data.extend(chunk)
                body = json.loads(data)
                if not isinstance(body, dict) or not isinstance(body.get("data"), list):
                    raise ValueError
                record["model_listed"] = any(
                    isinstance(item, dict) and item.get("id") == "deepseek-flash"
                    for item in body["data"]
                )
    except (httpx.HTTPError, OSError, ValueError) as error:
        record["failure_type"] = type(error).__name__
else:
    record["failure_type"] = "CONTAINER_CREDENTIAL_OR_ROLE_MISMATCH"

record["elapsed_ms"] = round((perf_counter() - start) * 1000)
print(json.dumps(record))
"""


def main() -> int:
    os.umask(0o077)
    settings = {
        name: dict(
            line.split("=", 1) for line in (LOCAL / name).read_text().splitlines() if "=" in line
        )
        for name in FILES
    }
    secret = settings["model.env"].get(MODEL_KEY)
    if not secret or (LOCAL / "model.env").stat().st_mode & 0o077:
        raise SystemExit("Missing or unprotected local model credential.")
    env = {k: v for k, v in os.environ.items() if all(k not in s for s in settings.values())}
    compose = ["docker", "compose", "--project-name", "fra-p3-live"]
    for name in FILES:
        compose += ["--env-file", str(LOCAL / name)]
    compose += ["--profile", "p3", "--profile", "p3-provider"]

    def run(*args: str, payload: str | None = None) -> str:
        return subprocess.run(
            [*compose, *args], cwd=ROOT, env=env, input=payload, text=True,
            capture_output=True, timeout=90, check=True,
        ).stdout

    if run("ps", "--status", "running", "-q", "p3-agent", "p3-egress").strip():
        raise SystemExit("The pilot Agent or relay is already active.")
    nonce = secrets.token_bytes(32)
    challenge = json.dumps({
        "nonce": nonce.hex(), "proof": hmac.new(nonce, secret.encode(), hashlib.sha256).hexdigest(),
    })
    try:
        run("up", "-d", "--no-deps", "--force-recreate", "p3-egress")
        reply = run("run", "--rm", "--no-deps", "-T", "p3-agent", "python", "-c", CHECK,
                    payload=challenge)
        record = json.loads(reply)
    except (subprocess.SubprocessError, ValueError):
        raise SystemExit("Model-list preflight did not complete.") from None
    finally:
        try:
            run("stop", "p3-egress")
        except subprocess.SubprocessError:
            print("Unable to stop pilot relay; check local Compose state.")
    directory = LOCAL / "continuation"
    directory.mkdir(exist_ok=True)
    destination = directory / f"model-preflight-{secrets.token_hex(4)}.json"
    destination.write_text(json.dumps(record, indent=2) + "\n")
    print(json.dumps(record))
    return 0 if record["http_status"] == 200 and record["model_listed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
