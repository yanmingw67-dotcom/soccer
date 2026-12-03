#!/usr/bin/env python3
"""Run the approved December pilot in three bounded pre-match windows."""

import fcntl
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import subprocess
import time
from collections import Counter
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / "secrets" / "p3-live"
STATE = Path.home() / "Library/Application Support/FRA/p3-agent-batch-20261203"
REFRESH = STATE.parent / "p3-live-refresh"
ZONE = ZoneInfo("Asia/Shanghai")
IMAGE = "fra-p3-live-december-batch:local"
FIXTURES = (
    ("chelsea-liverpool", "bb31c865-d6fc-41ab-86fc-94a04b27864b", "2026-12-05T12:30:00+00:00"),
    ("brentford-man-city", "b6a83d1f-0bdf-419a-93d3-4f1e5093bbed", "2026-12-05T20:00:00+00:00"),
    ("tottenham-arsenal", "1d4c2a9e-21e2-4b57-b14f-a9e0b1014b54", "2026-12-06T16:30:00+00:00"),
)
BATCH = {"jobs": {match: f"dec26-quality-{key}" for key, match, _ in FIXTURES},
         "calls": 24, "tokens": 162000, "cost_micros": 432000}
SOURCES = "('fdo-v4-epl-2026-27','fdo-v4-epl-2026-27-ranks')"
TERMINAL = {"SUCCEEDED", "PARTIAL", "FAILED", "BLOCKED", "CANCELLED", "EXPIRED"}
AGENT = """
import hashlib
import hmac
import json
import os
import socket
import sys
from datetime import UTC, datetime
from uuid import UUID
from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.p3.agent import DeepSeekFlashProvider, token_count
from backend.app.p3.config import P3Settings
from backend.app.p3.worker import AgentWorker

checked = json.load(sys.stdin)
config = P3Settings()
assert os.environ["FRA_DB_USER"] == "fra_agent"
assert config.research_batch is not None
assert config.research_batch.model_dump(mode="json") == checked["batch"]
assert config.model_id == "deepseek-flash" and not config.deepseek_thinking
assert config.structured_repair_enabled and config.call_cost_micros == 18000
assert config.max_input_tokens == 6000 and config.max_output_tokens == 750
assert config.model_proxy == "http://p3-egress:8890"
assert config.model_key is not None
token = config.model_key.get_secret_value()
assert hmac.compare_digest(
    hmac.new(bytes.fromhex(checked["nonce"]), token.encode(), hashlib.sha256).hexdigest(),
    checked["proof"],
)
with socket.create_connection(("p3-egress", 8890), timeout=5):
    pass

class MeteredDeepSeek(DeepSeekFlashProvider):
    def completion_usage(self, body):
        incoming, outgoing = super().completion_usage(body)
        usage = body.get("usage") or {}
        try:
            request_id = str(UUID(str(body.get("id"))))
        except ValueError:
            request_id = None
        choices = body.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        reason = choice.get("finish_reason") if isinstance(choice, dict) else None
        allowed = {"stop", "length", "content_filter", "aborted", "insufficient_system_resource"}
        print(json.dumps({
            "response_at": datetime.now(UTC).isoformat(), "request_id": request_id,
            "input_tokens": incoming, "output_tokens": outgoing,
            "cache_hit": token_count(usage.get("prompt_cache_hit_tokens")),
            "cache_miss": token_count(usage.get("prompt_cache_miss_tokens")),
            "finish_reason": reason if isinstance(reason, str) and reason in allowed else None,
        }), flush=True)
        return incoming, outgoing

engine = build_engine(Settings())
try:
    assert AgentWorker(engine, config, service_factory=MeteredDeepSeek).process()
finally:
    engine.dispose()
"""


def env_file(name: str) -> dict[str, str]:
    return dict(row.split("=", 1) for row in (LOCAL / name).read_text().splitlines() if "=" in row)


def write_json(path: Path, data: Any) -> None:
    temp = path.with_suffix(".new")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def event(case: str, stage: str, **details: Any) -> None:
    with (STATE / "events.jsonl").open("a") as stream:
        stream.write(json.dumps({"at": datetime.now(UTC).isoformat(), "case": case,
                                 "stage": stage, **details}, ensure_ascii=False) + "\n")


def sql(statement: str) -> str:
    return subprocess.check_output([
        "docker", "exec", "fra-p3-live-postgres-1", "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1",
        "-U", "fra_bootstrap", "-d", "fra", "-c", statement,
    ], text=True, stderr=subprocess.DEVNULL, timeout=12).strip()


def public_address(host: str) -> str:
    # Docker's default resolver is currently unavailable on this pilot host.
    reply = subprocess.check_output(
        ["dig", "+short", "+time=3", "+tries=2", "@1.1.1.1", host, "A"],
        text=True, stderr=subprocess.DEVNULL, timeout=9,
    )
    for candidate in reply.splitlines():
        try:
            address = ipaddress.IPv4Address(candidate)
        except ipaddress.AddressValueError:
            continue
        if address.is_global:
            return str(address)
    raise RuntimeError("PROVIDER_DNS_UNAVAILABLE")


def compose_agent(name: str, secret: str) -> None:
    files = ["runtime.env", "agent-settings.env", "model.env"]
    command = ["docker", "compose", "--project-name", "fra-p3-live"]
    env = os.environ.copy()
    for file in files:
        command += ["--env-file", str(LOCAL / file)]
        for key in env_file(file):
            env.pop(key, None)
    address = public_address("api.deepseek.com")
    override = STATE / "relay-network.json"
    write_json(override, {"services": {"p3-egress": {
        "extra_hosts": {"api.deepseek.com": address},
    }}})
    command += ["-f", str(ROOT / "compose.yaml"), "-f", str(override),
                "--profile", "p3", "--profile", "p3-provider"]
    env.update({
        "FRA_RUNTIME_IMAGE": IMAGE, "FRA_P3_MODEL_ENABLED": "true",
        "FRA_P3_MODEL_PROTOCOL": "deepseek", "FRA_P3_MODEL_ID": "deepseek-flash",
        "FRA_P3_DEEPSEEK_THINKING": "false", "FRA_P3_STRUCTURED_REPAIR_ENABLED": "true",
        "FRA_P3_MODEL_TIMEOUT": "20", "FRA_P3_MODEL_APPROVAL": "FRA-P3-LIVE-20261203-THREE",
        "FRA_P3_DEEPSEEK_INPUT_MICROS_PER_MILLION": "2000000",
        "FRA_P3_DEEPSEEK_OUTPUT_MICROS_PER_MILLION": "8000000",
        "FRA_P3_MAX_INPUT_TOKENS": "6000", "FRA_P3_MAX_OUTPUT_TOKENS": "750",
        "FRA_P3_DAILY_CALLS": "24", "FRA_P3_DAILY_TOKENS": "162000",
        "FRA_P3_DAILY_COST_MICROS": "432000", "FRA_P3_CALL_COST_MICROS": "18000",
        "FRA_P3_RESEARCH_BATCH": json.dumps(BATCH, separators=(",", ":")),
    })

    def run(*args: str, **kw: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*command, *args], cwd=ROOT, env=env, text=True,
                              check=True, stderr=subprocess.DEVNULL, **kw)

    nonce = secrets.token_bytes(32)
    proof = hmac.new(nonce, secret.encode(), hashlib.sha256).hexdigest()
    if run("ps", "--status", "running", "-q", "p3-agent", "p3-egress",
           stdout=subprocess.PIPE, timeout=10).stdout.strip():
        raise RuntimeError("PILOT_CONTAINER_ACTIVE")
    try:
        run("up", "-d", "--no-deps", "--force-recreate", "p3-egress",
            stdout=subprocess.DEVNULL, timeout=25)
        time.sleep(2)
        with (STATE / f"{name}-usage.jsonl").open("a") as log:
            run("run", "--rm", "--no-deps", "-T", "p3-agent", "python", "-c", AGENT, stdout=log,
                input=json.dumps({"batch": BATCH, "nonce": nonce.hex(), "proof": proof}),
                timeout=185)
    finally:
        run("stop", "p3-egress", stdout=subprocess.DEVNULL, timeout=25)


def refresh_source(source: str) -> str | None:
    reply = subprocess.run([
        "docker", "exec", "fra-p3-live-p3-trusted-1", "python", "-m", "backend.app.p3", "probe",
        source,
    ], text=True, capture_output=True, timeout=65, check=False)
    body = json.loads(reply.stdout)
    if reply.returncode:
        return str(body.get("error_code", "P3_SOURCE_UNAVAILABLE"))
    return "P3_SOURCE_QUARANTINE" if body.get("quarantined") else None


def record_result(name: str, report: dict[str, Any], attempts: list[dict[str, Any]]) -> None:
    body = report["body"]
    coverage = Counter(e["factor"] for e in body["evidence"])
    metering = []
    path = STATE / f"{name}-usage.jsonl"
    if path.exists():
        for line in path.read_text().splitlines():
            record = json.loads(line)
            record["metered_cny"] = None
            hit, miss, output = record["cache_hit"], record["cache_miss"], record["output_tokens"]
            if (all(type(v) is int for v in (hit, miss, output))
                    and hit + miss == record["input_tokens"]):
                when = datetime.fromisoformat(record["response_at"]).astimezone(ZONE)
                peak = when.weekday() < 5 and (9 <= when.hour < 12 or 14 <= when.hour < 18)
                cost = (hit * Decimal("0.02") + miss + output * 4) * (2 if peak else 1)
                record["metered_cny"] = str(cost / 1_000_000)
            metering.append(record)
    write_json(STATE / f"{name}-audit.json", {
        "run_id": report["item_id"], "status": body["status"], "sha256": report["sha256"],
        "cutoff": report["cutoff"], "frozen_at": report["created_at"], "coverage": dict(coverage),
        "attempts": attempts, "usage": metering, "account_debit_verified": False,
        "node_audit": body["node_audit"],
        "valid_facts": sum(claim["kind"] == "FACT" for claim in body["claims"]),
        "valid_inferences": sum(claim["kind"] == "INFERENCE" for claim in body["claims"]),
        "explicit_unknowns": sum(claim["kind"] == "UNKNOWN" and bool(claim.get("missing_fields"))
                                 for claim in body["claims"]),
    })
    lines = [
        f"# {body['teams'][0]} 对 {body['teams'][1]}",
        "",
        f"研究状态为 `{body['status']}`。截止时间为 {report['cutoff']}，冻结时间为 "
        f"{report['created_at']}，计划开球为 {body['kickoff']}。",
        "",
        f"报告 ID `{report['item_id']}`。SHA-256 `{report['sha256']}`。",
        "",
        "| 模型 | 主胜 | 平 | 客胜 |", "|---|---:|---:|---:|",
    ]
    for family, values in sorted(body["predictions"].items()):
        probs = values["distribution"]["derived"]["wdl_home_draw_away"]
        lines.append(f"| {family} | " + " | ".join(f"{p:.2%}" for p in probs) + " |")
    lines += ["", "## 专项与综合", ""]
    for claim in body["claims"]:
        refs = ", ".join(claim.get("evidence_refs", []))
        opposing = ", ".join(claim.get("counter_evidence_refs", []))
        gaps = ", ".join(claim.get("missing_fields", []))
        lines.append(f"- **{claim['node']}**　{claim['statement']} {claim.get('rationale', '')}"
                     f" 证据 {refs or '无'}。反证 {opposing or '无'}。缺失项 {gaps or '无'}。")
    lines += ["", "## 证据覆盖与调用", ""]
    for factor in ("FORM", "RANK", "LINEUP", "INJURY", "TACTICS", "NEWS"):
        lines.append(f"- {factor}　{coverage.get(factor, 0)}")
    for attempt in attempts:
        lines.append(f"- {attempt['node']}　{attempt['outcome']}，耗时 {attempt['elapsed_ms']} ms，"
                     f"输入／输出 {attempt['input_tokens']}／{attempt['output_tokens']} Token。")
    cost = sum(Decimal(row["metered_cny"]) for row in metering if row["metered_cny"] is not None)
    rated = sum(row["metered_cny"] is not None for row in metering)
    lines.append(f"- 可按实测计价的响应 {rated}／{len(attempts)}，已核算 ¥{cost}，账户实扣待核。")
    (STATE / f"{name}.md").write_text("\n".join(lines) + "\n")


def run_case(name: str, match: str, kickoff: datetime, client: httpx.Client, secret: str) -> None:
    summary = STATE / f"{name}-terminal.json"
    if summary.exists():
        return
    job_key = BATCH["jobs"][match]
    found = sql(f"SELECT id FROM fra.p3_jobs WHERE namespace='REAL' AND idem_key='{job_key}'")
    now = datetime.now(UTC)
    if not found and now >= kickoff - timedelta(minutes=14):
        event(name, "WINDOW_EXPIRED_NO_JOB")
        write_json(summary, {"status": "WINDOW_EXPIRED_NO_JOB", "observed_at": now.isoformat()})
        return
    if now < kickoff - timedelta(minutes=58):
        return
    if not found:
        retry_file = STATE / f"{name}-source-refresh.json"
        tries = json.loads(retry_file.read_text()) if retry_file.exists() else []
        if len(tries) >= 3 or (
            tries and now < datetime.fromisoformat(tries[-1]) + timedelta(minutes=10)
        ):
            return
        # Local supplier network recovery may occur between windows. Never use stale evidence.
        with (REFRESH / "continuation/refresh.lock").open("a") as refresh_lock:
            fcntl.flock(refresh_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            write_json(retry_file, [*tries, now.isoformat()])
            error = refresh_source("fdo-v4-epl-2026-27")
            if error:
                event(name, "SOURCE_REFRESH_REJECTED", code=error)
                return
            time.sleep(7)
            rank_error = refresh_source("fdo-v4-epl-2026-27-ranks")
            if rank_error:
                event(name, "RANK_NOT_FRESH", code=rank_error)

    def detail() -> dict[str, Any]:
        response = client.get(f"/api/v1/jobs/{UUID(found)}")
        response.raise_for_status()
        item, = response.json()["items"]
        assert item["match_id"] == match
        return item

    if found and (item := detail())["state"] in TERMINAL:
        collect(name, client, item, summary)
        return
    if datetime.now(UTC) >= kickoff - timedelta(minutes=12):
        event(name, "MODEL_WINDOW_CLOSED")
        if datetime.now(UTC) >= kickoff:
            write_json(summary, {"status": "WINDOW_CLOSED_UNFROZEN", "job_id": found})
        return
    live = sql(f"""
        SELECT count(*) FROM fra.match_revisions v WHERE namespace='REAL' AND match_id='{match}'
          AND revision=(SELECT max(revision) FROM fra.match_revisions WHERE namespace='REAL'
                        AND match_id='{match}')
          AND status='SCHEDULED' AND kickoff_utc='{kickoff.isoformat()}' AND kickoff_utc > now()
    """)
    if live != "1":
        event(name, "SCHEDULE_NOT_CONFIRMED")
        return
    if sql(f"""
        SELECT count(*) FROM fra.p3_items i JOIN fra.p3_jobs j ON j.id=i.job_id
        WHERE j.namespace='REAL' AND j.ai AND j.idem_key<>'{job_key}'
          AND i.state IN ('READY','AGENT','QUEUED','RUNNING')
    """) != "0":
        event(name, "UNRELATED_ACTIVE_JOB")
        return
    if sql(f"""
        SELECT count(*) FROM fra.p3_sources WHERE namespace='REAL'
        AND llm_allowed AND source NOT IN {SOURCES}
    """) != "0":
        event(name, "UNREVIEWED_EGRESS_CONFIGURATION")
        return
    flags = (
        "UPDATE fra.p3_sources SET llm_allowed={enabled} "
        f"WHERE namespace='REAL' AND source IN {SOURCES}"
    )
    try:
        sql(flags.format(enabled="true"))
        if not found:
            response = client.post("/api/v1/jobs", json={
                "idempotency_key": job_key, "kind": "MATCH_RESEARCH",
                "match_ids": [match], "ai": True,
            })
            response.raise_for_status()
            found = response.json()["id"]
            event(name, "JOB_CREATED", job_id=found)
        for _ in range(28):
            item = detail()
            if item["state"] in TERMINAL:
                collect(name, client, item, summary)
                return
            if item["state"] in {"READY", "AGENT"}:
                compose_agent(name, secret)
                break
            time.sleep(2)
        for _ in range(26):
            item = detail()
            if item["state"] in TERMINAL:
                collect(name, client, item, summary)
                return
            time.sleep(2)
        event(name, "JOB_AWAITING_TERMINAL")
    finally:
        sql(flags.format(enabled="false"))


def collect(name: str, client: httpx.Client, item: dict[str, Any], output: Path) -> None:
    item_id = UUID(item["id"])
    if item["state"] in {"SUCCEEDED", "PARTIAL"}:
        response = client.get(f"/api/v1/research/runs/{item_id}")
        response.raise_for_status()
        report = response.json()
        attempts = json.loads(sql(f"""
            SELECT COALESCE(jsonb_agg(jsonb_build_object(
                'node',node,'at',at,'outcome',outcome,'input_tokens',input_tokens,
                'output_tokens',output_tokens,'elapsed_ms',elapsed_ms,'reserved_tokens',reserved_tokens,
                'reserved_micros',reserved_cost_micros) ORDER BY at,id),'[]'::jsonb)
            FROM fra.p3_attempts WHERE item_id='{item_id}'
        """))
        cutoff, frozen = (datetime.fromisoformat(report[key]) for key in ("cutoff", "created_at"))
        assert cutoff <= frozen < datetime.fromisoformat(report["body"]["deadline"])
        canonical = json.dumps(report["body"], sort_keys=True, ensure_ascii=False,
                               separators=(",", ":"))
        assert hashlib.sha256(canonical.encode()).hexdigest() == report["sha256"]
        write_json(STATE / f"{name}-report.json", report)
        record_result(name, report, attempts)
    write_json(output, item)
    event(name, "JOB_TERMINAL", state=item["state"], code=item.get("error_code"))


def batch_audit() -> bool:
    cases = {}
    reports = []
    for name, match, _ in FIXTURES:
        terminal = STATE / f"{name}-terminal.json"
        audit = STATE / f"{name}-audit.json"
        cases[name] = (json.loads(terminal.read_text()) if terminal.exists()
                       else {"status": "PENDING"})
        if audit.exists():
            reports.append(json.loads(audit.read_text()) | {"match_id": match})
    attempts = [attempt for report in reports for attempt in report["attempts"]]
    outcomes = Counter(a["outcome"] for a in attempts)
    returned = sum(outcomes[code] for code in (
        "OK", "P3_CLAIM_SCHEMA", "P3_CLAIM_UNSUPPORTED", "P3_CLAIM_DUPLICATE",
        "P3_CLAIM_REPAIR_SCOPE",
    ))
    structure_pass = returned - outcomes["P3_CLAIM_SCHEMA"] - outcomes["P3_CLAIM_REPAIR_SCOPE"]
    repairs = Counter(node["repair"] for report in reports for node in report["node_audit"].values()
                      if node["repair"] is not None)
    keys = ",".join(f"'{key}'" for key in BATCH["jobs"].values())
    ledger = json.loads(sql(f"""
        SELECT json_build_object('calls',count(*),
           'reserved_tokens',COALESCE(sum(a.reserved_tokens),0),
           'reserved_cost_micros',COALESCE(sum(a.reserved_cost_micros),0))
        FROM fra.p3_attempts a JOIN fra.p3_items i ON i.id=a.item_id
        JOIN fra.p3_jobs j ON j.id=i.job_id
        WHERE j.namespace='REAL' AND j.idem_key IN ({keys})
    """))
    write_json(STATE / "batch-audit.json", {
        "namespace": "REAL", "cases": cases, "reports": reports,
        "authorization": BATCH, "database_ledger": ledger,
        "before": {
            "node_completion_responses": 4, "structure_pass": 2,
            "structure_and_evidence_pass": 1, "valid_facts": 0, "valid_inferences": 1,
            "complete_distinct_matches": 0, "reports": 1, "metered_cny": "0.00553892",
        },
        "after": {
            "node_completion_responses": returned, "structure_pass": structure_pass,
            "structure_and_evidence_pass": outcomes["OK"], "repairs": dict(repairs),
            "valid_facts": sum(report["valid_facts"] for report in reports),
            "valid_inferences": sum(report["valid_inferences"] for report in reports),
            "explicit_unknowns": sum(report["explicit_unknowns"] for report in reports),
            "complete_distinct_matches": len({report["match_id"] for report in reports
                                              if report["status"] == "COMPLETE"}),
            "metered_cny": str(sum((Decimal(usage["metered_cny"])
                                    for report in reports for usage in report["usage"]
                                    if usage["metered_cny"] is not None), Decimal(0))),
            "account_billed_cny": None,
        },
    })
    return len(reports) == 3 or all(cases[name].get("status") != "PENDING" for name in cases)


def main() -> int:
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    deployment = STATE / "verified-deployment.json"
    if not deployment.exists():
        return 2
    now = datetime.now(UTC)
    due = [(name, match, datetime.fromisoformat(kickoff)) for name, match, kickoff in FIXTURES
           if not (STATE / f"{name}-terminal.json").exists()
           and now >= datetime.fromisoformat(kickoff) - timedelta(minutes=58)]
    if not due:
        return 0
    expected = json.loads(deployment.read_text())["image_id"]
    for kind, name in (("image", IMAGE), ("container", "fra-p3-live-p3-trusted-1")):
        field = "{{.Id}}" if kind == "image" else "{{.Image}}"
        actual = subprocess.check_output(
            ["docker", kind, "inspect", "--format", field, name], text=True, timeout=10,
        ).strip()
        if actual != expected:
            event("batch", "DEPLOYMENT_IMAGE_MISMATCH", target=kind)
            return 2
    with (STATE / "batch.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if (LOCAL / "model.env").stat().st_mode & 0o077:
            return 2
        secret = env_file("model.env").get("FRA_P3_MODEL_KEY")
        if not secret:
            return 2
        headers = {"Authorization": "Bearer " + env_file("runtime.env")["FRA_P3_WEB_TOKEN"],
                   "Origin": "http://127.0.0.1:4173"}
        with httpx.Client(base_url="http://127.0.0.1:55093", headers=headers,
                          trust_env=False, timeout=8) as client:
            for name, match, kickoff in due:
                try:
                    run_case(name, match, kickoff, client, secret)
                except (OSError, subprocess.SubprocessError, httpx.HTTPError, ValueError,
                        AssertionError, RuntimeError) as error:
                    event(name, "EXECUTION_BLOCKED", error_type=type(error).__name__)
        if batch_audit():
            subprocess.run(["launchctl", "remove", "com.fra.p3-live.december-batch"], check=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
