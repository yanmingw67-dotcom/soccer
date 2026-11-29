"""Explicit REAL evidence scope registry. New sources and seasons fail closed."""

import json
from dataclasses import dataclass
from pathlib import Path

from backend.app.ingest.contracts import InputError, Manifest, json_hash


@dataclass(frozen=True)
class EvidenceScope:
    source_key: str
    competition: str
    seasons: frozenset[str]
    d2_seasons: frozenset[str]
    review_ref: str


P1_EPL = EvidenceScope(
    "openfootball",
    "epl",
    frozenset({"2023-24", "2024-25"}),
    frozenset({"2023-24", "2024-25"}),
    "docs/p1-r1-evidence.md",
)

EVIDENCE_SCOPES = {(scope.source_key, scope.competition): scope for scope in (P1_EPL,)}


def require_p2_admission(manifest: Manifest) -> None:
    if manifest.source_key != "openfootball-p2":
        return
    registry = json.loads(Path(__file__).with_name("p2-source-admission.json").read_bytes())
    selected = registry.get(f"{manifest.competition_key}/{manifest.season_key}")
    base = "https://github.com/openfootball/football.json/blob/"
    pin = "e6744429ee395bc86f247348c6184bb08d4eb361"
    if (
        not selected
        or json_hash(manifest.model_dump(mode="json")) != selected["manifest_sha256"]
        or manifest.upstream_uri != f"{base}{pin}/{selected['source_path']}"
        or manifest.csv_sha256 != selected["csv_sha256"]
        or manifest.upstream_sha256 != selected["upstream_sha256"]
        or manifest.authorization_ref != f"{base}{pin}/LICENSE.md"
        or manifest.conservative_approval is not None
        or manifest.conservative_rows
        or manifest.identity != "DOUBLE_ROUND_ROBIN"
    ):
        raise InputError("P2_OPENFOOTBALL_SCOPE_NOT_AUTHORIZED")
