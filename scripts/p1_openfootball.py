"""Convert pinned, locally obtained CC0 OpenFootball snapshots to the FRA CSV contract."""

import argparse
import csv
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from typing import Any

UPSTREAM = "e6744429ee395bc86f247348c6184bb08d4eb361"
BASE = f"https://github.com/openfootball/football.json/blob/{UPSTREAM}"
START_END = {
    "2023-24": ("2023-08-01", "2024-06-01", 1246),
    "2024-25": ("2024-08-01", "2025-06-01", 1115),
}
UPSTREAM_HASHES = {
    "2023-24": "03e13eafbf78dfe00d7e89dd3bf6643986eb6e8fd86c7664aeb8c5bc0bed88d0",
    "2024-25": "c3d18f552d83382cd4b6b21127adbbfe38e7f8618ddc979fb5404f2df07d0a75",
}
EVIDENCE = {
    "2023-24": (
        "https://www.premierleague.com/en/news/3537201",
        "2023-06-16T00:00:00+01:00",
        {
            ("2023-08-11", "burnley-fc", "manchester-city-fc"): "20:00",
            ("2023-08-12", "afc-bournemouth", "west-ham-united-fc"): "15:00",
            ("2023-08-12", "brighton-hove-albion-fc", "luton-town-fc"): "15:00",
            ("2023-08-12", "everton-fc", "fulham-fc"): "15:00",
            ("2023-08-12", "sheffield-united-fc", "crystal-palace-fc"): "15:00",
            ("2023-08-12", "newcastle-united-fc", "aston-villa-fc"): "17:30",
            ("2023-08-13", "brentford-fc", "tottenham-hotspur-fc"): "14:00",
            ("2023-08-13", "chelsea-fc", "liverpool-fc"): "16:30",
            ("2023-08-14", "manchester-united-fc", "wolverhampton-wanderers-fc"): "20:00",
        },
    ),
    "2024-25": (
        "https://www.premierleague.com/en/news/4040106",
        "2024-06-29T00:00:00+01:00",
        {
            ("2024-08-16", "manchester-united-fc", "fulham-fc"): "20:00",
            ("2024-08-17", "ipswich-town-fc", "liverpool-fc"): "12:30",
            ("2024-08-17", "arsenal-fc", "wolverhampton-wanderers-fc"): "15:00",
            ("2024-08-17", "everton-fc", "brighton-hove-albion-fc"): "15:00",
            ("2024-08-17", "newcastle-united-fc", "southampton-fc"): "15:00",
            ("2024-08-17", "nottingham-forest-fc", "afc-bournemouth"): "15:00",
            ("2024-08-17", "west-ham-united-fc", "aston-villa-fc"): "17:30",
            ("2024-08-18", "brentford-fc", "crystal-palace-fc"): "14:00",
            ("2024-08-18", "chelsea-fc", "manchester-city-fc"): "16:30",
            ("2024-08-19", "leicester-city-fc", "tottenham-hotspur-fc"): "20:00",
        },
    ),
}
HEADER = (
    "Div",
    "Date",
    "Time",
    "HomeTeam",
    "AwayTeam",
    "FTHG",
    "FTAG",
    "FTR",
    "Status",
    "ScheduleAvailableAt",
    "ScheduleEvidence",
)


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def key(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")


def convert(folder: Path, season: str) -> None:
    data = (folder / f"{season}.json").read_bytes()
    if digest(data) != UPSTREAM_HASHES[season]:
        raise ValueError("upstream SHA-256 mismatch")
    document = json.loads(data)
    season_name = START_END[season]
    source = f"{BASE}/{season}/en.1.json"
    article, availability, corroborated = EVIDENCE[season]
    pairs: set[tuple[str, str]] = set()
    aliases: dict[str, str] = {}
    chosen: set[tuple[str, str, str]] = set()
    eligible: list[str] = []
    totals = 0
    with (folder / f"{season}.csv").open("w", encoding="utf-8", newline="") as output:
        writer = csv.writer(output, lineterminator="\n")
        writer.writerow(HEADER)
        for entry in document["matches"]:
            day, clock = entry["date"], entry.get("time", "")
            home, away = entry["team1"], entry["team2"]
            goals_home, goals_away = entry["score"]["ft"]
            pair = (key(home), key(away))
            if pair in pairs or home == away:
                raise ValueError("unverified double round robin identity")
            pairs.add(pair)
            for name in (home, away):
                if aliases.setdefault(key(name), name) != name:
                    raise ValueError("ambiguous canonical key")
            is_corroborated = (day, *pair) in corroborated
            if is_corroborated:
                if corroborated[day, *pair] != clock:
                    raise ValueError("reviewed kickoff differs from source")
                chosen.add((day, *pair))
            date.fromisoformat(day)
            totals += goals_home + goals_away
            result = "H" if goals_home > goals_away else "A" if goals_home < goals_away else "D"
            cells = [
                "EPL",
                day,
                clock,
                home,
                away,
                str(goals_home),
                str(goals_away),
                result,
                "FINISHED",
                availability if is_corroborated else "",
                article if is_corroborated else "",
            ]
            if is_corroborated:
                serialized = json.dumps(cells, separators=(",", ":"), ensure_ascii=False)
                eligible.append(digest(serialized.encode()))
            writer.writerow(cells)
    if chosen != set(corroborated):
        raise ValueError("reviewed fixture not found")
    if len(aliases) != 20 or len(pairs) != 380 or totals != season_name[2]:
        raise ValueError("competition coverage or known goal totals differ")
    manifest: dict[str, Any] = {
        "adapter": "openfootball-csv",
        "mapping_version": "epl-openfootball-1",
        "source_key": "openfootball",
        "dataset_kind": "REAL",
        "competition_key": "epl",
        "country": "England",
        "season_key": season,
        "starts_on": season_name[0],
        "ends_on": season_name[1],
        "expected_matches": 380,
        "provider_competition": "EPL",
        "provider_season": season,
        "source_timezone": "Europe/London",
        "encoding": "utf-8",
        "date_format": "%Y-%m-%d",
        "time_precision": "MIXED",
        "status_semantics": "EXPLICIT",
        "identity": "DOUBLE_ROUND_ROBIN",
        "identity_evidence": article,
        "authorization_ref": f"{BASE}/LICENSE.md",
        "uri": f"{source}#fra-csv-v1",
        "filename": f"{season}.csv",
        "csv_sha256": digest((folder / f"{season}.csv").read_bytes()),
        "upstream_sha256": UPSTREAM_HASHES[season],
        "upstream_uri": source,
        "aliases": [
            {
                "alias": name,
                "team_key": slug,
                "name": name,
                "valid_from": season_name[0],
                "valid_to": season_name[1],
                "reviewed_by": "Codex",
                "evidence": f"{source}#exact-season-label",
            }
            for slug, name in sorted(aliases.items())
        ],
        "conservative_approval": "FRA user approval 2026-11-29, reviewed matchweek 1 only",
        "conservative_rows": sorted(eligible),
    }
    (folder / f"{season}.manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        json.dumps(
            {
                "season": season,
                "raw_csv_lines": len(pairs),
                "teams": len(aliases),
                "goals": totals,
                "upstream_sha256": UPSTREAM_HASHES[season],
                "csv_sha256": manifest["csv_sha256"],
                "conservative_allowlist": len(eligible),
            }
        )
    )


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("folder", type=Path)
    args = cli.parse_args()
    for season in START_END:
        convert(args.folder, season)


if __name__ == "__main__":
    main()
