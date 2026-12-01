"""Node-specific output contracts and evidence combinations for model-authored analysis."""

from collections.abc import Iterable
from itertools import combinations, product
from typing import Any, get_args
from uuid import UUID

from backend.app.p3.analysis import (
    FACTORS,
    Analysis,
    ClaimRejected,
    Confidence,
    Direction,
    Mechanism,
    Missing,
    verify,
)
from backend.app.p3.evidence import AgentInput, Evidence, EvidenceFactor, Node

FORM_RULES: tuple[Mechanism, ...] = ("FORM_EDGE", "RECOVERY_EDGE")
SQUAD_RULES: tuple[Mechanism, ...] = ("AVAILABILITY_RISK", "AVAILABILITY_CONFLICT")
TACTICS_RULES: tuple[Mechanism, ...] = ("STYLE_CONTRAST", "RANK_EDGE", "QUALIFICATION_PRESSURE")
RULES: dict[Node, tuple[Mechanism, ...]] = {
    "FORM": FORM_RULES, "SQUAD": SQUAD_RULES, "TACTICS": TACTICS_RULES,
    "SYNTHESIS": (*FORM_RULES, *SQUAD_RULES, *TACTICS_RULES,
                  "MARKET_CONTEXT", "MODEL_DISAGREEMENT"),
}
REQUIREMENTS: dict[Mechanism, str] = {
    "FORM_EDGE": "HOME+AWAY FORM with unequal (goals_for-goals_against)/matches; favor higher.",
    "RECOVERY_EDGE": "HOME+AWAY FORM rest_days_upper_bound gap >1; favor higher.",
    "RANK_EDGE": "HOME+AWAY RANK, same source, unequal numeric value; favor smaller.",
    "AVAILABILITY_RISK": "One INJURY absence, favor other team; counter only same-player starter.",
    "AVAILABILITY_CONFLICT": "INJURY absence + counter LINEUP starter, same player+team; UNCLEAR.",
    "STYLE_CONTRAST": "HOME+AWAY PRESSING vs LOW_BLOCK; NEUTRAL/UNCLEAR; counter ROTATION.",
    "QUALIFICATION_PRESSURE": "One NEWS QUALIFICATION_POSSIBLE; UNCLEAR; no counter.",
    "MARKET_CONTEXT": "One MARKET; NEUTRAL; no counter.",
    "MODEL_DISAGREEMENT": "One MODEL winner_count >1; UNCLEAR; no counter.",
}
UNKNOWN_EXAMPLE: dict[Node, tuple[EvidenceFactor, Missing]] = {
    "FORM": ("FORM", "sample_size"), "SQUAD": ("LINEUP", "current_lineup"),
    "TACTICS": ("TACTICS", "confirmed_tactics"), "SYNTHESIS": ("LINEUP", "current_lineup"),
}
EXAMPLE_REFS = tuple(UUID(int=index) for index in range(1, 4))
SCHEMA_VERSION = "p3-agent-claims-v2"
PROMPT_VERSION = "p3-live-node-evidence-v2"


def schema_prompt(node: Node) -> dict[str, Any]:
    factor, gap = UNKNOWN_EXAMPLE[node]
    a, b, c = EXAMPLE_REFS
    fact_factor: EvidenceFactor = "RANK" if node == "TACTICS" else factor
    if node == "SQUAD":
        inference = Analysis(factor_key="INJURY", kind="INFERENCE", mechanism="AVAILABILITY_RISK",
                             evidence_refs=(b,), confidence="LOW", direction="AWAY")
    elif node == "TACTICS":
        inference = Analysis(factor_key="RANK", kind="INFERENCE", mechanism="RANK_EDGE",
                             evidence_refs=(b, c), confidence="LOW", direction="HOME")
    else:
        inference = Analysis(factor_key="FORM", kind="INFERENCE", mechanism="FORM_EDGE",
                             evidence_refs=(b, c), confidence="LOW", direction="HOME")
    examples = (
        Analysis(factor_key=fact_factor, kind="FACT", mechanism="OBSERVATION",
                 evidence_refs=(a,), confidence="HIGH", direction="NEUTRAL"),
        inference,
        Analysis(factor_key=factor, kind="UNKNOWN", mechanism="MISSING", missing_fields=(gap,)),
    )
    return {
        "factor_key": sorted(FACTORS[node]),
        "direction": get_args(Direction), "confidence": get_args(Confidence),
        "missing_fields": get_args(Missing),
        "mechanism": {
            "OBSERVATION": "One admitted FACT of factor_key.",
            **{key: REQUIREMENTS[key] for key in RULES[node]},
            "MISSING": "No evidence refs. Identify missing_fields for factor_key.",
        },
        "examples_only_never_cite_ids": [
            example.model_dump(mode="json", exclude_defaults=True) | {
                "direction": example.direction, "confidence": example.confidence,
            }
            for example in examples
        ],
    }


def combinations_for(
    mechanism: Mechanism, rows: dict[str, list[Evidence]],
) -> Iterable[tuple[tuple[Evidence, ...], tuple[Evidence, ...]]]:
    if mechanism in {"FORM_EDGE", "RECOVERY_EDGE", "RANK_EDGE", "STYLE_CONTRAST"}:
        factor = {"RANK_EDGE": "RANK", "STYLE_CONTRAST": "TACTICS"}.get(mechanism, "FORM")
        return (((a, b), ()) for a, b in combinations(rows.get(factor, []), 2) if a.team != b.team)
    if mechanism == "AVAILABILITY_CONFLICT":
        return (((a,), (b,)) for a, b in product(rows.get("INJURY", []), rows.get("LINEUP", []))
                if a.player == b.player and a.team == b.team)
    factor = {"AVAILABILITY_RISK": "INJURY", "QUALIFICATION_PRESSURE": "NEWS",
              "MARKET_CONTEXT": "MARKET", "MODEL_DISAGREEMENT": "MODEL"}[mechanism]
    return (((row,), ()) for row in rows.get(factor, []))


def eligible_combinations(
    inputs: AgentInput, node: Node, approved: dict[UUID, Evidence],
) -> dict[Mechanism, list[dict[str, Any]]]:
    """Show a bounded set of legal premises. The model still chooses and authors its claims."""
    by_factor: dict[str, list[Evidence]] = {}
    for row in approved.values():
        by_factor.setdefault(row.factor, []).append(row)
    evidence_index = {ref: index for index, ref in enumerate(approved, start=1)}
    options: dict[Mechanism, list[dict[str, Any]]] = {}
    for mechanism in RULES[node]:
        for support, counter in combinations_for(mechanism, by_factor):
            refs = tuple(row.id for row in support)
            opposing = tuple(row.id for row in counter)
            permitted: list[Direction] = []
            for direction in get_args(Direction):
                probe = Analysis(
                    factor_key=support[0].factor, kind="INFERENCE", mechanism=mechanism,
                    evidence_refs=refs, counter_evidence_refs=opposing,
                    direction=direction, confidence="LOW",
                )
                try:
                    verify(probe, approved, node, inputs, "candidate")
                except ClaimRejected:
                    continue
                permitted.append(direction)
            if permitted:
                options.setdefault(mechanism, []).append({
                    "support_rows": [evidence_index[ref] for ref in refs],
                    "counter_rows": [evidence_index[ref] for ref in opposing],
                    "direction": permitted,
                })
                if len(options[mechanism]) == 2:
                    break
    return options
