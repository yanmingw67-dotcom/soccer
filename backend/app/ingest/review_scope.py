"""Explicit REAL evidence scope registry. New sources and seasons fail closed."""

import json
from dataclasses import dataclass
from pathlib import Path

from backend.app.ingest.contracts import InputError, Manifest, Namespace, json_hash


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
    if manifest.source_key == P1_EPL.source_key and manifest.dataset_kind == Namespace.REAL:
        if (
            manifest.competition_key != P1_EPL.competition
            or manifest.season_key not in P1_EPL.seasons
        ):
            raise InputError("P1_OPENFOOTBALL_SCOPE_NOT_AUTHORIZED")
        return
    if manifest.source_key.startswith("openfootball-") and manifest.source_key.endswith("-txt-p2"):
        registry = json.loads(Path(__file__).with_name("p2-text-admission.json").read_bytes())
        scope = f"{manifest.source_key}/{manifest.competition_key}/{manifest.season_key}"
        entry = registry.get(scope)
        if (
            entry is None
            or manifest.upstream_uri != entry["upstream_uri"]
            or manifest.authorization_ref != entry["terms_ref"]
            or manifest.upstream_sha256 != entry["upstream_sha256"]
            or manifest.csv_sha256 != entry["csv_sha256"]
            or json_hash(manifest.model_dump(mode="json")) != entry["manifest_sha256"]
        ):
            raise InputError("P2_FOOTBALL_TXT_SCOPE_NOT_AUTHORIZED")
        return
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
