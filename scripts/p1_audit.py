"""Compare a preregistered real sample against the local source and a running FRA API."""

import argparse
import csv
import hashlib
import json
import random
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.request import ProxyHandler, build_opener
from zoneinfo import ZoneInfo

SEED = 20261129
SAMPLE_PER_SEASON = 16
SPECIAL = {
    "2023-24": {
        ("AFC Bournemouth", "Luton Town FC"): "abandoned_then_replayed",
        ("Arsenal FC", "Nottingham Forest FC"): "kickoff_delay_excluded_from_conservative_pit",
    },
    "2024-25": {
        ("Everton FC", "Liverpool FC"): "postponed_then_played",
        ("Ipswich Town FC", "Liverpool FC"): "promoted_team",
    },
}
OPENER = build_opener(ProxyHandler({}))


def get(address: str, path: str) -> Any:
    with OPENER.open(f"http://{address}/api/v1/{path}", timeout=10) as response:
        return json.load(response)


def select(season: str, source_rows: list[dict[str, str]]) -> list[tuple[int, str]]:
    selected: dict[int, str] = {
        0: "season_opening",
        len(source_rows) - 1: "season_final_source_row",
        next(
            i for i, row in enumerate(source_rows) if row["FTHG"] == row["FTAG"] == "0"
        ): "zero_zero",
        max(
            range(len(source_rows)),
            key=lambda i: sum(int(source_rows[i][field]) for field in ("FTHG", "FTAG")),
        ): "highest_total_goals",
    }
    for i, row in enumerate(source_rows):
        pair = (row["HomeTeam"], row["AwayTeam"])
        if pair in SPECIAL[season]:
            selected[i] = (
                f"{selected[i]}+{SPECIAL[season][pair]}" if i in selected else SPECIAL[season][pair]
            )
    transition = min(
        (i for i, row in enumerate(source_rows) if row["Date"] > f"{season[:4]}-10-27"),
        key=lambda i: source_rows[i]["Date"],
    )
    selected.setdefault(transition, "near_autumn_timezone_transition")
    remainder = [i for i in range(len(source_rows)) if i not in selected]
    r = random.Random(f"{SEED}-{season}")
    for i in r.sample(remainder, SAMPLE_PER_SEASON - len(selected)):
        selected[i] = "seeded_random"
    return sorted(selected.items())


def audit_season(folder: Path, address: str, season: str) -> list[dict[str, Any]]:
    with (folder / f"{season}.csv").open(newline="", encoding="utf-8") as stream:
        input_rows = list(csv.DictReader(stream))
    upstream = json.loads((folder / f"{season}.json").read_bytes())["matches"]
    manifest = json.loads((folder / f"{season}.manifest.json").read_bytes())
    all_matches: list[dict[str, Any]] = []
    paging: int | None = 0
    while paging is not None:
        page = get(address, f"matches?league=epl&season={season}&limit=100&offset={paging}")
        all_matches.extend(page["items"])
        paging = page["next_offset"]
    assert len(all_matches) == len(upstream) == len(input_rows) == 380
    lookup = {(match["home"], match["away"]): match["id"] for match in all_matches}

    result: list[dict[str, Any]] = []
    for i, rule in select(season, input_rows):
        raw = input_rows[i]
        original = upstream[i]
        match_id = lookup[raw["HomeTeam"], raw["AwayTeam"]]
        detail = get(address, f"matches/{match_id}")
        schedule, score = detail["schedule"][-1], detail["results"][-1]
        row_hash = hashlib.sha256(
            json.dumps(list(raw.values()), separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()
        goals = [int(raw["FTHG"]), int(raw["FTAG"])]
        expected_kickoff = (
            datetime.fromisoformat(f"{raw['Date']}T{raw['Time']}")
            .replace(tzinfo=ZoneInfo("Europe/London"))
            .astimezone(UTC)
            if raw["Time"]
            else None
        )
        actual_kickoff = (
            datetime.fromisoformat(schedule["kickoff_utc"]) if schedule["kickoff_utc"] else None
        )
        differences = []
        comparisons = {
            "home": (detail["home"], raw["HomeTeam"], original["team1"]),
            "away": (detail["away"], raw["AwayTeam"], original["team2"]),
            "date": (schedule["local_date"], raw["Date"], original["date"]),
            "kickoff_utc": (actual_kickoff, expected_kickoff),
            "score": ([score["goals_home"], score["goals_away"]], goals, original["score"]["ft"]),
            "status": (schedule["status"], score["status"], "FINISHED"),
            "precision": (schedule["time_precision"], "MINUTE" if raw["Time"] else "DATE"),
            "timezone": (schedule["source_timezone"], "Europe/London"),
            "raw_sha": (score["sha256"], manifest["csv_sha256"]),
            "row_hash": (score["line_hash"], row_hash),
            "raw_line": (score["line_number"], i + 2),
        }
        for key, values in comparisons.items():
            if any(v != values[0] for v in values[1:]):
                differences.append(key)
        assert not differences, f"{season} line {i + 2}: {differences}"
        result.append(
            {
                "sample_id": f"{season}-{i + 2:03d}",
                "season": season,
                "selection_rule": rule,
                "source_url": manifest["upstream_uri"],
                "source_array_index_zero_based": i,
                "csv_line": i + 2,
                "csv_sha256": score["sha256"],
                "row_hash": score["line_hash"],
                "match_id": match_id,
                "result_revision_id": score["id"],
                "home": detail["home"],
                "away": detail["away"],
                "local_date": schedule["local_date"],
                "local_time": raw["Time"],
                "kickoff_utc": schedule["kickoff_utc"],
                "time_precision": schedule["time_precision"],
                "source_timezone": schedule["source_timezone"],
                "goals_home": score["goals_home"],
                "goals_away": score["goals_away"],
                "status": score["status"],
                "availability_basis": score["availability_basis"],
                "available_at": score["available_at"],
                "automatic_diff_fields": "",
                "automatic_method": "pinned upstream JSON / derived CSV / PostgreSQL via FRA REST",
                "human_review_status": "PENDING_HUMAN",
                "human_reviewer": "",
            }
        )
    print(
        json.dumps(
            {
                "season": season,
                "api_match_count": len(all_matches),
                "samples": len(result),
                "automated_differences": 0,
                "human_review_status": "PENDING_HUMAN",
            }
        )
    )
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("address")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    audited = [row for season in SPECIAL for row in audit_season(args.folder, args.address, season)]
    with args.output.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=list(audited[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(audited)


if __name__ == "__main__":
    main()
