"""Build an offline P1-R1 packet from pinned OpenFootball and public push receipts."""

import argparse
import csv
import hashlib
import io
import json
import re
import subprocess
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

JSON_PIN = "e6744429ee395bc86f247348c6184bb08d4eb361"
ENGLAND_PIN = "9ee7a0c351805c99cc334478a9bf04b7d0432fec"
INITIAL_2024 = "08e2a2d9560d77e89e8d4d8877131928fc4196f8"
SEASONS = ("2023-24", "2024-25")
P1_APPROVAL = "fra-p1-d-plus-2-conditional-2026-11-29"
JSON_URL = "https://github.com/openfootball/football.json/blob/"
ENGLAND_URL = "https://github.com/openfootball/england/blob/"
INITIAL_REF = f"{ENGLAND_URL}{INITIAL_2024}/2024-25/1-premierleague.txt"
TZ = ZoneInfo("Europe/London")
SPECIAL = {
    "2023-24": {
        ("afc-bournemouth", "luton-town-fc"): "REPLAY",
        ("luton-town-fc", "burnley-fc"): "RESCHEDULED",
        ("arsenal-fc", "nottingham-forest-fc"): "RESCHEDULED",
        ("tottenham-hotspur-fc", "liverpool-fc"): "DISPUTED",
    },
    "2024-25": {
        ("everton-fc", "liverpool-fc"): "RESCHEDULED",
    },
}


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(["git", "-C", str(repo), *args])


@lru_cache
def is_ancestor(repo: Path, older: str, newer: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", older, newer], check=False
        ).returncode
        == 0
    )


def key(team: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", team.casefold()).strip("-")


def utc_time(day: str, clock: str) -> datetime:
    return datetime.combine(date.fromisoformat(day), time.fromisoformat(clock), TZ).astimezone(UTC)


def match_rows(repo: Path, commit: str, season: str) -> dict[tuple[str, str], dict[str, Any]]:
    rows = json.loads(git(repo, "show", f"{commit}:{season}/en.1.json"))["matches"]
    result = {(key(row["team1"]), key(row["team2"])): row for row in rows}
    if len(result) != len(rows):
        raise ValueError(f"ambiguous rows in {commit}/{season}")
    return result


def initial_calendar(repo: Path) -> dict[tuple[str, str], tuple[str, str | None]]:
    calendar: dict[tuple[str, str], tuple[str, str | None]] = {}
    day = clock = None
    for line in (
        git(repo, "show", f"{INITIAL_2024}:2024-25/1-premierleague.txt").decode().splitlines()
    ):
        calendar_line = re.fullmatch(r"\[\w{3} (\w{3})/(\d{1,2})\]", line.strip())
        if calendar_line:
            month = datetime.strptime(calendar_line[1], "%b").month
            year = 2024 if month >= 7 else 2025
            day = date(year, month, int(calendar_line[2])).isoformat()
            clock = None
            continue
        fixture = re.fullmatch(r"\s*(?:(\d{2}\.\d{2})\s+)?(.+?)\s{2,}-\s{2,}(.+?)\s*", line)
        if day and fixture:
            if fixture[1]:
                clock = fixture[1].replace(".", ":")
            pair = (key(fixture[2]), key(fixture[3]))
            if pair in calendar:
                raise ValueError("initial calendar contains duplicate identity")
            calendar[pair] = (day, clock)
    if len(calendar) != 380:
        raise ValueError(f"initial calendar did not yield 380 matches: {len(calendar)}")
    return calendar


def matches_calendar(
    row: dict[str, Any] | None,
    actual_date: str,
    actual_clock: str,
) -> bool:
    return bool(row and (row["date"], row.get("time")) == (actual_date, actual_clock))


def generate(folder: Path, receipts_path: Path) -> dict[str, Any]:
    json_repo = folder / "openfootball"
    england = folder / "r1/england"
    for repository, pin in ((json_repo, JSON_PIN), (england, ENGLAND_PIN)):
        if not git(repository, "show", f"{pin}:LICENSE.md").startswith(b"CC0 1.0 Universal"):
            raise ValueError("expected pinned CC0 license")
    receipts = json.loads(receipts_path.read_bytes())
    receipts.sort(key=lambda row: row["at"])
    if (
        not receipts
        or len({row["head"] for row in receipts}) != len(receipts)
        or any(
            row["public"] is not True
            or row["ref"] != "refs/heads/master"
            or not row["archive_url"].startswith("https://data.gharchive.org/")
            or datetime.fromisoformat(row["at"]).utcoffset() != timedelta(0)
            for row in receipts
        )
    ):
        raise ValueError("expected unique public UTC master push receipts")
    calendar = initial_calendar(england)
    reports: dict[str, Counter[str]] = defaultdict(Counter)
    all_claims: list[dict[str, Any]] = []

    for season in SEASONS:
        manifest = json.loads((folder / f"{season}.manifest.json").read_bytes())
        csv_bytes = (folder / f"{season}.csv").read_bytes()
        if hashlib.sha256(csv_bytes).hexdigest() != manifest["csv_sha256"]:
            raise ValueError("P1 archive CSV hash mismatch")
        p1_d2 = set(manifest["conservative_rows"])
        canonical = match_rows(json_repo, JSON_PIN, season)
        path = f"{season}/en.1.json"
        variants = defaultdict(set)
        scoreless: dict[tuple[str, str, str, str], str] = {}
        for commit in (
            git(json_repo, "log", "--reverse", "--format=%H", JSON_PIN, "--", path)
            .decode()
            .splitlines()
        ):
            for pair, row in match_rows(json_repo, commit, season).items():
                raw_score = row.get("score", {}).get("ft")
                if raw_score is None and row.get("time"):
                    scoreless.setdefault((*pair, row["date"], row["time"]), commit)
                variants[pair].add(
                    (row["date"], row.get("time"), tuple(raw_score) if raw_score else None)
                )

        published = []
        for receipt in receipts:
            head = receipt["head"]
            git(json_repo, "merge-base", "--is-ancestor", head, JSON_PIN)
            published.append((receipt, match_rows(json_repo, head, season)))

        for line, row in enumerate(csv.DictReader(io.StringIO(csv_bytes.decode())), 2):
            pair = (key(row["HomeTeam"]), key(row["AwayTeam"]))
            day, clock = row["Date"], row["Time"]
            value = (int(row["FTHG"]), int(row["FTAG"]))
            assert matches_calendar(canonical[pair], day, clock)
            assert tuple(canonical[pair]["score"]["ft"]) == value
            kickoff = utc_time(day, clock)
            row_hash = hashlib.sha256(
                json.dumps(list(row.values()), ensure_ascii=False, separators=(",", ":")).encode()
            ).hexdigest()
            common = {
                "season": season,
                "home": pair[0],
                "away": pair[1],
                "local_date": day,
                "kickoff_utc": kickoff.isoformat(),
                "score": value,
                "raw_sha256": manifest["csv_sha256"],
                "raw_line_sha256": row_hash,
            }
            reports[season]["screened"] += 1
            original = calendar.get(pair) if season == "2024-25" else None
            reason = SPECIAL[season].get(pair)
            if reason is None and any(v[2] is not None and v[2] != value for v in variants[pair]):
                reason = "CORRECTED"
            if reason is None and (
                (
                    original is not None
                    and (original[0] != day or (original[1] is not None and original[1] != clock))
                )
                or any(v[0] != day or (v[1] is not None and v[1] != clock) for v in variants[pair])
            ):
                reason = "RESCHEDULED"
            if reason:
                all_claims.append(
                    common
                    | {
                        "kind": "EXCLUSION",
                        "reason": reason,
                        "ref": f"{JSON_URL}{JSON_PIN}/{path}",
                        "review": "Known incident or inconsistent values across pinned history. "
                        f"Source CSV line {line}; compare initial calendar and Git variants.",
                    }
                )
                reports[season][f"exclusion_{reason.lower()}"] += 1

            schedule = strict = None
            for receipt, snapshot in published:
                candidate = snapshot.get(pair)
                if candidate is None or not matches_calendar(candidate, day, clock):
                    continue
                at = datetime.fromisoformat(receipt["at"])
                ft = candidate.get("score", {}).get("ft")
                if schedule is None and at < kickoff and ft is None:
                    schedule = receipt
                if (
                    strict is None
                    and at >= kickoff + timedelta(minutes=90)
                    and tuple(ft or ()) == value
                ):
                    strict = receipt
            if schedule is None and row_hash not in p1_d2:
                reports[season]["no_early_matching_schedule"] += 1
            elif schedule is not None and row_hash not in p1_d2:
                all_claims.append(
                    common
                    | {
                        "kind": "SCHEDULE",
                        "available_at": schedule["at"],
                        "ref": f"{JSON_URL}{schedule['head']}/{path}",
                        "publication_ref": schedule["archive_url"],
                        "review": f"Scoreless public snapshot; push event {schedule['id']}.",
                    }
                )
                reports[season]["schedule_proofs"] += 1
            if strict is None:
                reports[season]["no_public_score_snapshot"] += 1
            else:
                all_claims.append(
                    common
                    | {
                        "kind": "STRICT_RESULT",
                        "available_at": strict["at"],
                        "ref": f"{JSON_URL}{strict['head']}/{path}",
                        "publication_ref": strict["archive_url"],
                        "review": f"Full-time score in public snapshot; push event {strict['id']}.",
                    }
                )
                reports[season]["strict_proofs"] += 1

            preliminary = scoreless.get((*pair, day, clock))
            if row_hash in p1_d2:
                reports[season]["legacy_d_plus_2"] += 1
            elif (
                not reason
                and original
                and preliminary
                and strict
                and is_ancestor(json_repo, preliminary, strict["head"])
            ):
                all_claims.append(
                    common
                    | {
                        "kind": "D_PLUS_2",
                        "date_verified": True,
                        "normal_finish": True,
                        "change_screen": "CLEAR",
                        "approval": P1_APPROVAL,
                        "policy_version": "p1-v1",
                        "ref": f"{JSON_URL}{strict['head']}/{path}",
                        "change_ref": INITIAL_REF,
                        "review": "Initial date, matching scoreless ancestor and final score, "
                        "and no conflicting OpenFootball Git revision. "
                        f"Scoreless ancestor {preliminary}; result event {strict['id']}.",
                    }
                )
                reports[season]["d_plus_2_proofs"] += 1
            elif not reason:
                reports[season]["d_plus_2_insufficient_change_screen"] += 1

    proof = {
        "version": 1,
        "namespace": "REAL",
        "source_key": "openfootball",
        "terms_ref": f"{JSON_URL}{JSON_PIN}/LICENSE.md",
        "competition": "epl",
        "reviewed_by": "Codex P1-R1 evidence review",
        "claims": all_claims,
    }
    (folder / "r1/evidence-packet.json").write_text(json.dumps(proof, indent=2) + "\n")
    return {"source_counts": dict(reports), "packet_claims": len(all_claims)}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("push_receipts", type=Path)
    args = parser.parse_args()
    print(json.dumps(generate(args.folder, args.push_receipts), sort_keys=True))


if __name__ == "__main__":
    main()
