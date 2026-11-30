#!/usr/bin/env python3
"""Refresh the approved local EPL/LaLiga pilot and retain its outcome watch list."""

import argparse
import fcntl
import json
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = Path(os.environ.get("FRA_P3_LIVE_STATE_DIR", ROOT / "secrets" / "p3-live"))
FEEDS = LOCAL / "config" / "feeds.json"
LEAGUES = ("epl", "laliga")
UTC_NOW = "clock_timestamp()"


def docker(*args: str) -> str:
    executable = shutil.which("docker", path=os.environ.get("PATH"))
    if executable is None:
        raise RuntimeError("Docker CLI unavailable")
    return subprocess.check_output(
        [executable, *args], text=True, stderr=subprocess.DEVNULL, timeout=75,
    )


def query(sql: str) -> list[dict]:
    result = docker(
        "exec", "fra-p3-live-postgres-1", "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1",
        "-U", "fra_bootstrap", "-d", "fra", "-c", sql,
    )
    return [json.loads(line) for line in result.splitlines()]


def replace_json(path: Path, value: object, mode: int = 0o600) -> None:
    temporary = path.with_suffix(".new")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    temporary.chmod(mode)
    temporary.replace(path)


def refresh(source: str) -> dict:
    return json.loads(docker(
        "exec", "fra-p3-live-p3-trusted-1", "python", "-m", "backend.app.p3", "probe",
        source,
    ))


def future_targets(source: str, allowed: dict[str, int]) -> list[dict]:
    found = query(f"""
        SELECT json_build_object('fixture',split_part(l.source_match_key,':',2)::integer,
             'match',m.id,'kickoff',v.kickoff_utc,'home_key',h.team_key,'away_key',a.team_key,
             'home_id',m.home_id,'away_id',m.away_id)
        FROM fra.match_source_links l
        JOIN fra.data_sources s ON (l.namespace,l.source_id)=(s.namespace,s.id)
        JOIN fra.matches m ON (l.namespace,l.match_id)=(m.namespace,m.id)
        JOIN fra.teams h ON (m.namespace,m.home_id)=(h.namespace,h.id)
        JOIN fra.teams a ON (m.namespace,m.away_id)=(a.namespace,a.id)
        JOIN LATERAL (SELECT status,kickoff_utc FROM fra.match_revisions v
          WHERE (v.namespace,v.match_id)=(m.namespace,m.id)
          ORDER BY revision DESC LIMIT 1) v ON true
        WHERE l.namespace='REAL' AND s.source_key='{source}'
          AND v.status='SCHEDULED' AND v.kickoff_utc>{UTC_NOW}
          AND v.kickoff_utc<={UTC_NOW}+interval '10 days'
        ORDER BY v.kickoff_utc,m.id LIMIT 30
    """)
    for target in found:
        target["home"] = allowed[target.pop("home_key")]
        target["away"] = allowed[target.pop("away_key")]
    return found


def archive_watch() -> None:
    manifest = LOCAL / "free-pilot.json"
    if not manifest.exists():
        manifest = ROOT / "reports/p3-live-audit/free-pilot.json"
    old = json.loads(manifest.read_text())
    wanted = {run["run_id"]: run["report_sha256"]
              for league in old["leagues"] for run in league["runs"]}
    reports = query("""
        SELECT json_build_object('run_id',r.item_id,'report_sha256',r.sha256,
            'match_id',r.match_id,'planned_kickoff_at_freeze',p.kickoff,
            'result_id',v.id,'result_available_at',v.available_at)
        FROM fra.p3_reports r JOIN fra.p3_proofs p USING (namespace,snapshot_id,match_id,cutoff)
        LEFT JOIN LATERAL (
           SELECT id,available_at,status,revision FROM fra.match_results v
           WHERE (r.namespace,r.match_id)=(v.namespace,v.match_id)
           ORDER BY revision DESC LIMIT 1
        ) v ON v.status='FINISHED' AND v.available_at<=clock_timestamp()
        WHERE r.namespace='REAL'
    """)
    proof_file = LOCAL / "continuation" / "actual-kickoff-proofs.json"
    proofs = json.loads(proof_file.read_text()) if proof_file.exists() else {}
    watched = []
    for report in reports:
        if report["run_id"] not in wanted:
            continue
        proof = proofs.get(report["match_id"])
        watched.append(report | {
            "actual_kickoff": proof["actual_kickoff"] if proof else None,
            "kickoff_evidence": proof["source_url"] if proof else "PENDING_INDEPENDENT_PROOF",
        })
    if {r["run_id"]: r["report_sha256"] for r in watched} != wanted:
        raise RuntimeError("Original report manifest mismatch")
    replace_json(LOCAL / "continuation" / "archive-watch.json", watched)
    outcomes = sum(bool(report["result_id"]) for report in watched)
    print(f"Archived reports {len(watched)}; official results {outcomes}")


def main() -> int:
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument("--archive-only", action="store_true")
    parsed = args.parse_args()
    os.umask(0o077)
    (LOCAL / "continuation").mkdir(exist_ok=True)
    with (LOCAL / "continuation" / "refresh.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if parsed.archive_only:
            archive_watch()
            return 0
        feeds = json.loads(FEEDS.read_text())
        by_key = {row["key"]: row for row in feeds}
        bindings = {
            row["manifest"]["source_key"]: {
                t["team_key"]: int(t["provider_id"]) for t in row["teams"]
            }
            for row in json.loads(FEEDS.with_name("mappings.json").read_text())
        }
        errors = []
        for league in LEAGUES:
            source = f"fdo-v4-{league}-2026-27"
            try:
                fixtures = refresh(source)
                if fixtures.get("quarantined"):
                    raise RuntimeError("Formal import quarantine")
                targets = future_targets(source, bindings[source])
                if targets:
                    rank = by_key[source + "-ranks"]
                    rank["native"]["targets"] = targets
                    replace_json(FEEDS, feeds, 0o644)
                    time.sleep(7)
                    ranks = refresh(source + "-ranks")
                    print(f"{league} ranks {ranks.get('observations', 0)}", flush=True)
                print(f"{league} refreshed at {datetime.now(UTC).isoformat()}", flush=True)
            except (subprocess.SubprocessError, ValueError, KeyError, RuntimeError) as error:
                errors.append(league)
                print(f"{league} refresh stopped at {type(error).__name__}", flush=True)
            if league != LEAGUES[-1]:
                time.sleep(7)
        archive_watch()
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
