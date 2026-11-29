"""Prepare a pinned, regular-season OpenFootball cohort before importing it."""

import argparse
import csv
import hashlib
import json
import re
import subprocess
import unicodedata
from collections import Counter
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from backend.app.ingest.contracts import InputError, local_clock

PIN = "e6744429ee395bc86f247348c6184bb08d4eb361"
BASE = "https://github.com/openfootball/football.json/blob/"
LICENSE = f"{BASE}{PIN}/LICENSE.md"
SOURCE = "openfootball-p2"
SEASONS = ("2021-22", "2022-23", "2023-24", "2024-25", "2025-26", "2025")
# source code, competition key, country, timezone (None when source clock basis is unverified)
COMPETITIONS = (
    ("en.1", "epl", "England", "Europe/London"),
    ("es.1", "laliga", "Spain", "Europe/Madrid"),
    ("de.1", "bundesliga", "Germany", "Europe/Berlin"),
    ("it.1", "serie-a", "Italy", "Europe/Rome"),
    ("fr.1", "ligue-1", "France", "Europe/Paris"),
    ("en.2", "championship", "England", "Europe/London"),
    ("es.2", "segunda", "Spain", "Europe/Madrid"),
    ("de.2", "bundesliga-2", "Germany", "Europe/Berlin"),
    ("it.2", "serie-b", "Italy", "Europe/Rome"),
    ("fr.2", "ligue-2", "France", "Europe/Paris"),
    ("pt.1", "primeira", "Portugal", "Europe/Lisbon"),
    ("nl.1", "eredivisie", "Netherlands", "Europe/Amsterdam"),
    ("be.1", "belgian-first", "Belgium", "Europe/Brussels"),
    ("at.1", "austrian-bundesliga", "Austria", "Europe/Vienna"),
    ("at.2", "austrian-second", "Austria", "Europe/Vienna"),
    ("en.3", "league-one", "England", "Europe/London"),
    ("en.4", "league-two", "England", "Europe/London"),
    ("gr.1", "greek-super", "Greece", "Europe/Athens"),
    ("tr.1", "super-lig", "Türkiye", "Europe/Istanbul"),
    ("jp.1", "j1", "Japan", "Asia/Tokyo"),
    ("br.1", "brasileirao-a", "Brazil", None),
    ("br.2", "brasileirao-b", "Brazil", None),
    ("dz.1", "algerian-ligue-1", "Algeria", "Africa/Algiers"),
    ("ma.1", "botola", "Morocco", None),
    ("au.1", "a-league", "Australia", None),
    ("ar.1", "argentina-primera", "Argentina", None),
    ("mls", "mls", "United States and Canada", None),
    ("sco.1", "scottish-premiership", "Scotland", "Europe/London"),
)
DIVISION_SIZES = {
    "en.1": 20,
    "es.1": 20,
    "de.1": 18,
    "it.1": 20,
    "en.2": 24,
    "es.2": 22,
    "de.2": 18,
    "it.2": 20,
    "fr.2": 18,
    "pt.1": 18,
    "nl.1": 18,
    "be.1": 16,
    "at.1": 12,
    "at.2": 16,
    "en.3": 24,
    "en.4": 24,
    "gr.1": 14,
    "jp.1": 20,
    "br.1": 20,
    "br.2": 20,
    "dz.1": 16,
    "ma.1": 16,
}
ROUND = re.compile(r"(?:(?:Regular, )?Matchday (\d+)|(\d+)\. Round)")
CANONICAL_LABELS = {("Netherlands", "sc-heerenveen"): "sc Heerenveen"}
FIELDS = (
    "Div",
    "Date",
    "Time",
    "HomeTeam",
    "AwayTeam",
    "FTHG",
    "FTAG",
    "Status",
    "ScheduleAvailableAt",
    "ScheduleEvidence",
    "ResultAvailableAt",
    "ResultEvidence",
)


def blob(repo: Path, commit: str, name: str) -> bytes | None:
    result = subprocess.run(
        ["git", "-C", str(repo), "show", f"{commit}:{name}"], capture_output=True, check=False
    )
    return result.stdout if result.returncode == 0 else None


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def slug(name: str) -> str:
    plain = unicodedata.normalize("NFKD", name.casefold()).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")


def score(row: dict[str, Any]) -> list[int] | None:
    value = row.get("score", {}).get("ft")
    return list(value) if value is not None else None


def ordered_pair(row: dict[str, Any]) -> tuple[str, str]:
    return row["team1"], row["team2"]


def dates(season: str) -> tuple[date, date]:
    if "-" in season:
        start = int(season[:4])
        return date(start, 7, 1), date(start + 1, 6, 30)
    return date(int(season), 1, 1), date(int(season), 12, 31)


def regulation(row: dict[str, Any], maximum: int = 60) -> bool:
    parsed = ROUND.fullmatch(row.get("round", ""))
    return (
        parsed is not None
        and 1 <= int(parsed[1] or parsed[2]) <= maximum
        and not (set(row.get("score", {})) - {"ft", "ht"})
    )


def normalized_clock(raw: str | None) -> str:
    if re.fullmatch(r"[0-9]{1,2}:[0-9]{2}", raw or ""):
        return (raw or "").zfill(5)
    return ""


def proof(
    row: dict[str, Any],
    receipts: list[tuple[dict[str, Any], dict[tuple[str, str], list[dict[str, Any]]]]],
    zone: str | None,
    path: str,
) -> tuple[str, str, str, str]:
    # With no validated venue clock basis we archive dates and withhold timing claims.
    clock = normalized_clock(row.get("time"))
    if zone is None or not clock:
        return ("", "", "", "")
    try:
        kickoff = local_clock(date.fromisoformat(row["date"]), time.fromisoformat(clock), zone)
    except (InputError, ValueError):
        return ("", "", "", "")
    matching = []
    pair = ordered_pair(row)
    identity = tuple(row.get(field) for field in ("round", "date", "time"))
    for receipt, rows in receipts:
        versions = rows.get(pair, [])
        candidates = [
            x
            for x in versions
            if tuple(x.get(field) for field in ("round", "date", "time")) == identity
        ]
        if len(candidates) == 1:
            matching.append((receipt, candidates[0]))
    scheduled = finished = ("", "")
    for receipt, candidate in matching:
        at = datetime.fromisoformat(receipt["at"])
        ref = f"{BASE}{receipt['head']}/{path}"
        if not scheduled[0] and at <= kickoff and score(candidate) is None:
            scheduled = (receipt["at"], ref)
        if (
            not finished[0]
            and score(row) is not None
            and score(candidate) == score(row)
            and (kickoff + timedelta(minutes=90) <= at)
        ):
            finished = (receipt["at"], ref)
    return (*scheduled, *finished)


def prepare(
    repo: Path,
    directory: Path,
    receipts: list[dict[str, Any]],
    matrix_only: bool,
) -> list[dict[str, Any]]:
    if not (blob(repo, PIN, "LICENSE.md") or b"").startswith(b"CC0 1.0 Universal"):
        raise ValueError("Pinned CC0 license unavailable")
    eligible_receipts = [r for r in receipts if r["status"] == "VERIFIED_BY_CODEX"]
    matrix: list[dict[str, Any]] = []
    for code, competition, country, zone in COMPETITIONS:
        for season in SEASONS:
            if competition == "epl" and season in {"2023-24", "2024-25"}:
                continue
            source_path = f"{season}/{code}.json"
            raw = blob(repo, PIN, source_path)
            if raw is None:
                continue
            document = json.loads(raw)
            matches = document["matches"]
            overview: dict[str, Any] = {
                "source_path": source_path,
                "competition": competition,
                "season": season,
                "country": country,
                "source_name": document["name"],
                "upstream_sha256": sha(raw),
                "archive_rows": len(matches),
            }
            matrix.append(overview)
            teams = DIVISION_SIZES.get(code)
            if code == "fr.1":
                teams = 20 if season in {"2021-22", "2022-23"} else 18
            if code == "tr.1":
                teams = {"2024-25": 19, "2025-26": 18}.get(season)
            if teams is None:
                overview.update(status="BLOCKED", reason="REGULAR_IDENTITY_UNVERIFIED")
                continue
            start, end = dates(season)
            excluded: Counter[str] = Counter()
            regular = []
            for row in matches:
                if not regulation(row, 2 * (teams - 1)):
                    excluded["non_regular_stage_or_score"] += 1
                    continue
                if not start <= date.fromisoformat(row["date"]) <= end:
                    excluded["outside_season_dates"] += 1
                    continue
                regular.append(row)
            labels = {club for row in regular for club in ordered_pair(row)}
            aliases = {slug(club): club for club in labels}
            pairs = Counter(map(ordered_pair, regular))
            overview.update(
                expected=teams * (teams - 1),
                expected_basis="registered field size * (size - 1)",
                excluded=dict(excluded),
                duplicate_ordered_pairs=sum(n - 1 for n in pairs.values()),
                identity_conflicts=len(labels) - len(aliases),
            )
            if (
                not regular
                or len(labels) != teams
                or len(aliases) != teams
                or any(h == a or n > 1 for (h, a), n in pairs.items())
                or any(not key or len(key) > 80 for key in aliases)
                or len(regular) > teams * (teams - 1)
            ):
                overview.update(status="BLOCKED", reason="REGULAR_IDENTITY_CONFLICT")
                continue
            example = next((row for row in regular if score(row) is not None), None)
            if example is None:
                overview.update(status="BLOCKED", reason="NO_REGULATION_SCORE")
                continue
            overview.update(
                status="REVIEWED",
                sample={key: example[key] for key in ("date", "round", "team1", "team2")}
                | {"ft": score(example)},
                timezone=zone,
                scores=sum(score(row) is not None for row in regular),
            )
            if matrix_only:
                continue
            histories = []
            for receipt in eligible_receipts:
                body = blob(repo, receipt["head"], source_path)
                if body is None:
                    continue
                subprocess.run(
                    ["git", "-C", str(repo), "merge-base", "--is-ancestor", receipt["head"], PIN],
                    check=True,
                )
                by_pair: dict[tuple[str, str], list[dict[str, Any]]] = {}
                for historic in json.loads(body)["matches"]:
                    if regulation(historic, 2 * (teams - 1)):
                        by_pair.setdefault(ordered_pair(historic), []).append(historic)
                histories.append((receipt, by_pair))
            stem = f"{competition}-{season}"
            path = directory / f"{stem}.csv"
            sample_proofs: Counter[str] = Counter()
            with path.open("w", encoding="utf-8", newline="") as handle:
                writer = csv.writer(handle, lineterminator="\n")
                writer.writerow(FIELDS)
                for row in regular:
                    goals = score(row)
                    fields = proof(row, histories, zone, source_path)
                    clock = normalized_clock(row.get("time")) if zone else ""
                    if clock and zone is not None:
                        try:
                            local_clock(
                                date.fromisoformat(row["date"]), time.fromisoformat(clock), zone
                            )
                        except (InputError, ValueError):
                            clock = ""
                            sample_proofs["ambiguous_clock_date_only"] += 1
                    sample_proofs["schedule"] += bool(fields[0])
                    sample_proofs["strict_result"] += bool(fields[2])
                    writer.writerow(
                        [
                            code,
                            row["date"],
                            clock,
                            *ordered_pair(row),
                            *(goals if goals is not None else ("", "")),
                            "FINISHED" if goals is not None else "SCHEDULED",
                            *fields,
                        ]
                    )
            url = f"{BASE}{PIN}/{source_path}"
            manifest = {
                "adapter": "openfootball-csv",
                "mapping_version": "p2-openfootball-1",
                "source_key": SOURCE,
                "competition_key": competition,
                "country": country,
                "season_key": season,
                "starts_on": start.isoformat(),
                "ends_on": end.isoformat(),
                "expected_matches": teams * (teams - 1),
                "provider_competition": code,
                "provider_season": season,
                "source_timezone": zone or "UTC",
                "encoding": "utf-8",
                "date_format": "%Y-%m-%d",
                "time_precision": "MIXED" if zone else "DATE",
                "status_semantics": "EXPLICIT",
                "identity": "DOUBLE_ROUND_ROBIN",
                "identity_evidence": url,
                "authorization_ref": LICENSE,
                "uri": f"{url}#fra-p2-regular-csv-v1",
                "filename": path.name,
                "csv_sha256": sha(path.read_bytes()),
                "upstream_sha256": sha(raw),
                "upstream_uri": url,
                "aliases": [
                    {
                        "alias": label,
                        "team_key": key,
                        "name": CANONICAL_LABELS.get((country, key), label),
                        "valid_from": start.isoformat(),
                        "valid_to": end.isoformat(),
                        "reviewed_by": "Codex exact upstream label",
                        "evidence": url,
                    }
                    for key, label in sorted(aliases.items())
                ],
            }
            (directory / f"{stem}.json").write_bytes(raw)
            (directory / f"{stem}.manifest.json").write_text(
                json.dumps(manifest, ensure_ascii=False)
            )
            overview.update(proofs=dict(sample_proofs), csv_sha256=manifest["csv_sha256"])
    return matrix


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--matrix-only", action="store_true")
    parser.add_argument(
        "--receipts", type=Path, default=Path("docs/sources/p2-public-push-receipts.json")
    )
    options = parser.parse_args()
    options.output.mkdir(exist_ok=True, parents=True)
    matrix = prepare(
        options.repo.resolve(),
        options.output,
        json.loads(options.receipts.read_bytes()),
        options.matrix_only,
    )
    print(json.dumps(matrix, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
