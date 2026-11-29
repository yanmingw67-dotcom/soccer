"""Prepare reviewed regular-season Football.TXT score archives with UNKNOWN availability."""

import argparse
import csv
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path
from typing import Any

from backend.app.ingest.contracts import Manifest, json_hash
from scripts.p2_openfootball import CANONICAL_LABELS, FIELDS, blob, dates, sha, slug

PINS = {
    "england": ("9ee7a0c351805c99cc334478a9bf04b7d0432fec", Path("data/p1/r1/england")),
    "espana": ("80035a93dd4920985af52aa097a54a6fb888563b", Path("data/p2/sources/espana")),
    "italy": ("48954d163c312aa705efacb64f771267031fe6eb", Path("data/p2/sources/italy")),
    "europe": ("63df627f3c87ce71708f016522ea236cf74332c3", Path("data/p2/sources/europe")),
}
OLD = ("2021-22", "2022-23", "2023-24")
RECENT = OLD + ("2024-25", "2025-26")
YEARLY = ("2023", "2024", "2025")
# Only competition-seasons with no imported JSON. Multi-group competitions are excluded.
SCOPES = (
    ("england", "league-one", "England", "Europe/London", "{season}/3-league1.txt", OLD, 24),
    (
        "england",
        "league-two",
        "England",
        "Europe/London",
        "{season}/4-league2.txt",
        OLD + ("2025-26",),
        24,
    ),
    (
        "england",
        "national-league",
        "England",
        "Europe/London",
        "{season}/5-nationalleague.txt",
        RECENT,
        24,
    ),
    ("espana", "segunda", "Spain", "Europe/Madrid", "{season}/2-liga2.txt", OLD, 22),
    ("italy", "serie-b", "Italy", "Europe/Rome", "{season}/2-serieb.txt", OLD, 20),
    ("europe", "ligue-2", "France", "Europe/Paris", "france/{season}_fr2.txt", OLD, 20),
    (
        "europe",
        "eerste-divisie",
        "Netherlands",
        "Europe/Amsterdam",
        "netherlands/{season}_nl2.txt",
        OLD + ("2024-25",),
        20,
    ),
    (
        "europe",
        "liga-portugal-2",
        "Portugal",
        "Europe/Lisbon",
        "portugal/{season}_pt2.txt",
        OLD + ("2024-25",),
        18,
    ),
    ("europe", "eliteserien", "Norway", "Europe/Oslo", "norway/{season}_no1.txt", YEARLY, 16),
    ("europe", "allsvenskan", "Sweden", "Europe/Stockholm", "sweden/{season}_se1.txt", YEARLY, 16),
)
MONTHS = {m: i + 1 for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split())}
WEEKDAY = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
DAY = re.compile(
    r"(?P<weekday>Mon|Tue|Wed|Thu|Fri|Sat|Sun) (?P<month>[A-Z][a-z]{2}) "
    r"(?P<day>\d{1,2})(?: (?P<year>20\d{2}))?"
)
ROUND = re.compile(r"▪\s*(?:Matchday (\d+)|(\d+)\. Round)")
OLD_SCORE = re.compile(r"(.+?)\s{2,}(\d{1,2})-(\d{1,2})(?: \(\d+-\d+\))?\s{2,}(.+)")
NEW_SCORE = re.compile(r"(.+?)\s{2,}v\s+(.+?)\s{2,}(\d{1,2})-(\d{1,2})(?: \(\d+-\d+\))?")
INVALID = re.compile(
    r"\b(aet|awd|awarded|abandoned|postponed|cancelled|canceled|walkover|void)\b",
    flags=re.IGNORECASE,
)


def read_scores(
    raw: bytes,
    season: str,
    expected_teams: int,
) -> tuple[list[tuple[str, str, str, int, int]], dict[str, int]]:
    start, end = dates(season)
    lines = raw.decode("utf-8-sig").splitlines()
    selected = []
    rejected: Counter[str] = Counter()
    active = False
    day = None
    for line in lines:
        line = line.strip()
        if not line or line.startswith(("=", "#")):
            continue
        if line.startswith("▪"):
            parsed = ROUND.fullmatch(line)
            active = parsed is not None and 1 <= int(parsed[1] or parsed[2]) <= (
                2 * (expected_teams - 1)
            )
            day = None
            if not active:
                rejected["non_regular_stage_headers"] += 1
            continue
        if not active:
            continue
        if calendar := DAY.fullmatch(line):
            month = MONTHS.get(calendar["month"])
            if not month:
                day = None
                continue
            year = int(
                calendar["year"]
                or (start.year if start.year == end.year or month >= 7 else end.year)
            )
            try:
                day = date(year, month, int(calendar["day"]))
            except ValueError:
                day = None
                continue
            if not start <= day <= end or WEEKDAY[day.weekday()] != calendar["weekday"]:
                day = None
            continue
        if INVALID.search(line) or line.startswith(("[", "@")):
            rejected["uncertain_settlement_or_note_lines"] += 1
            continue
        line = re.sub(r"^\d{1,2}:\d{2}\s+", "", line)
        modern = NEW_SCORE.fullmatch(line)
        legacy = OLD_SCORE.fullmatch(line)
        if modern and day:
            home, away, h, a = modern.groups()
        elif legacy and day:
            home, h, a, away = legacy.groups()
        else:
            rejected["missing_score_or_unsupported_line"] += 1
            continue
        # Trailing notes may contain a score correction or status. Record only plain team labels.
        if any(re.search(r"[\[\]{}()@]|\s{2,}", club) for club in (home, away)):
            rejected["unsupported_team_or_note"] += 1
            continue
        selected.append((day.isoformat(), home, away, int(h), int(a)))
    return selected, dict(rejected)


def prepare(
    output: Path,
    review_only: bool,
) -> tuple[list[dict[str, Any]], dict[str, dict[str, str]]]:
    matrix: list[dict[str, Any]] = []
    registry: dict[str, dict[str, str]] = {}
    for repo_name, competition, country, zone, template, seasons, size in SCOPES:
        pin, repo = PINS[repo_name]
        base = f"https://github.com/openfootball/{repo_name}/blob/{pin}"
        if not (blob(repo, pin, "LICENSE.md") or b"").startswith(b"CC0 1.0 Universal"):
            raise ValueError(f"Pinned CC0 license unavailable: {repo_name}")
        source_key = f"openfootball-{repo_name}-txt-p2"
        target = output / repo_name
        target.mkdir(parents=True, exist_ok=True)
        source = {
            "source_key": source_key,
            "namespace": "REAL",
            "terms_status": "APPROVED",
            "name": f"OpenFootball {repo_name} Football.TXT P2",
            "terms_ref": f"{base}/LICENSE.md",
            "verified_at": "2026-11-29T11:14:00Z",
            "allowed_use": "CC0 archive only; historic publication and kickoff minute unverified.",
            "coverage": "Pinned regular-season files in the P2 text admission registry.",
        }
        (target / "source.json").write_text(json.dumps(source))
        for season in seasons:
            field_size = 23 if competition == "national-league" and season == "2021-22" else size
            if competition == "ligue-2" and season == "2023-24":
                field_size = 20
            expected = field_size * (field_size - 1)
            source_path = template.format(season=season)
            raw = blob(repo, pin, source_path)
            record: dict[str, Any] = {
                "repo": repo_name,
                "source_pin": pin,
                "competition": competition,
                "season": season,
                "country": country,
                "expected": expected,
                "timezone": zone,
                "status": "BLOCKED",
                "source_path": source_path,
                "expected_basis": "field size * (field size - 1)",
            }
            matrix.append(record)
            if raw is None:
                record["reason"] = "PINNED_FILE_MISSING"
                continue
            matches, exclusions = read_scores(raw, season, field_size)
            teams = {club for row in matches for club in row[1:3]}
            aliases = {slug(club): club for club in teams}
            pairs = Counter((row[1], row[2]) for row in matches)
            record.update(
                upstream_sha256=sha(raw),
                excluded=exclusions,
                duplicate_ordered_pairs=sum(n - 1 for n in pairs.values()),
                identity_conflicts=len(teams) - len(aliases),
            )
            if (
                len(teams) != field_size
                or len(aliases) != field_size
                or len(matches) > expected
                or any(h == a or n != 1 for (h, a), n in pairs.items())
                or any(not key or len(key) > 80 for key in aliases)
            ):
                record["reason"] = "REGULAR_IDENTITY_CONFLICT"
                record["parsed_scores_before_gate"] = len(matches)
                continue
            record.update(
                status="REVIEWED",
                scores=len(matches),
                sample=matches[0],
                proofs={"strict_result": 0, "schedule": 0},
            )
            if review_only:
                continue
            stem = f"{competition}-{season}"
            path = target / f"{stem}.csv"
            with path.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow(FIELDS)
                for day, home, away, h, a in matches:
                    writer.writerow(
                        [competition, day, "", home, away, h, a, "FINISHED", "", "", "", ""]
                    )
            start, end = dates(season)
            starts_on, ends_on = start.isoformat(), end.isoformat()
            uri = f"{base}/{source_path}"
            manifest = {
                "adapter": "mapped-csv",
                "mapping_version": "p2-football-txt-1",
                "source_key": source_key,
                "competition_key": competition,
                "country": country,
                "season_key": season,
                "starts_on": starts_on,
                "ends_on": ends_on,
                "expected_matches": expected,
                "provider_competition": competition,
                "provider_season": season,
                "source_timezone": zone,
                "encoding": "utf-8",
                "date_format": "%Y-%m-%d",
                "time_precision": "DATE",
                "status_semantics": "EXPLICIT",
                "identity": "DOUBLE_ROUND_ROBIN",
                "identity_evidence": uri,
                "authorization_ref": source["terms_ref"],
                "uri": f"{uri}#fra-p2-regular-csv-v1",
                "filename": path.name,
                "csv_sha256": sha(path.read_bytes()),
                "upstream_sha256": sha(raw),
                "upstream_uri": uri,
                "aliases": [
                    {
                        "alias": label,
                        "team_key": key,
                        "name": CANONICAL_LABELS.get((country, key), label),
                        "valid_from": starts_on,
                        "valid_to": ends_on,
                        "reviewed_by": "Codex exact upstream label",
                        "evidence": uri,
                    }
                    for key, label in sorted(aliases.items())
                ],
            }
            record["csv_sha256"] = manifest["csv_sha256"]
            (target / f"{stem}.json").write_bytes(raw)
            (target / f"{stem}.manifest.json").write_text(json.dumps(manifest, ensure_ascii=False))
            registry[f"{source_key}/{competition}/{season}"] = {
                "manifest_sha256": json_hash(
                    Manifest.model_validate(manifest).model_dump(mode="json")
                ),
                "upstream_uri": uri,
                "upstream_sha256": sha(raw),
                "csv_sha256": record["csv_sha256"],
                "terms_ref": source["terms_ref"],
            }
    return matrix, registry


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("output", type=Path)
    cli.add_argument("--matrix-only", action="store_true")
    cli.add_argument("--registry", type=Path)
    args = cli.parse_args()
    matrix, registry = prepare(args.output, args.matrix_only)
    if args.registry is not None and not args.matrix_only:
        args.registry.write_text(json.dumps(registry, indent=2, sort_keys=True) + "\n")
    print(json.dumps(matrix, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
