"""Synthetic replay of analyst responses. No sockets or live Provider calls."""

import json
from collections.abc import Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from test_p3_contracts import LocalBudget, checkpoint, input_for
from test_p3_r1_analysis import contradiction

from backend.app.ingest.contracts import InputError
from backend.app.p3.agent import FakeProvider, ProviderFault, ResearchAgent
from backend.app.p3.analysis import FACTORS, Analysis, resolve, verify
from backend.app.p3.evidence import Evidence


def fact(ref: str) -> dict[str, Any]:
    return {"factor_key": "FORM", "kind": "FACT", "mechanism": "OBSERVATION",
            "evidence_refs": [ref], "direction": "NEUTRAL", "confidence": "HIGH"}


def unknown(factor: str = "FORM", gap: str = "sample_size") -> dict[str, Any]:
    return {"factor_key": factor, "kind": "UNKNOWN", "mechanism": "MISSING",
            "direction": "UNCLEAR", "confidence": "UNKNOWN", "missing_fields": [gap]}


class Scripted(FakeProvider):
    def __init__(self, replies: Callable[[dict[str, Any]], list[dict[str, Any]]]) -> None:
        self.requests: list[dict[str, Any]] = []
        self.replies = replies

    def complete(self, prompt: str) -> tuple[str, int, int]:
        payload = json.loads(prompt)
        self.requests.append(payload)
        return json.dumps({"analyses": self.replies(payload)}), 50, 20


@pytest.mark.parametrize(("defect", "field", "reason", "category"), [
    ({"mechanism": "PRIVATE_ECHO"}, "mechanism", "literal_error", "SCHEMA"),
    ({"mechanism": None}, "mechanism", "missing", "SCHEMA"),
    ({"direction": "PRIVATE_ECHO"}, "direction", "literal_error", "SCHEMA"),
    ({"missing_fields": ["PRIVATE_ECHO"]}, "missing_fields", "literal_error", "SCHEMA"),
    ({"evidence_refs": ["future"]}, "evidence_refs", "REFERENCE_NOT_ADMITTED", "EVIDENCE"),
    ({"factor_key": "INJURY"}, "factor_key", "FACTOR_NOT_ALLOWED", "EVIDENCE"),
])
def test_bad_claim_is_isolated_and_audit_has_only_safe_fields(
    defect: dict[str, Any], field: str, reason: str, category: str,
) -> None:
    data = input_for()
    accepted = fact(str(data.evidence[0].id))
    bad = accepted | defect
    if defect == {"mechanism": None}:
        del bad["mechanism"]
    if defect == {"evidence_refs": ["future"]}:
        bad["evidence_refs"] = [str(data.evidence[1].id)]
    fake = Scripted(lambda prompt: [accepted, bad] if prompt["task"] == "FORM" else [])
    node = ResearchAgent(fake, LocalBudget(), checkpoint, 1).run(data)[0]
    assert node.analyses == (Analysis.model_validate(accepted),)
    assert node.quality == "PARTIALLY_VALIDATED"
    issue, = node.diagnostics
    assert (issue.index, issue.field, issue.reason, issue.category) == (1, field, reason, category)
    assert "PRIVATE_ECHO" not in issue.model_dump_json()
    assert str(data.evidence[1].id) not in issue.model_dump_json()


def test_node_contracts_give_examples_and_allowed_direction_with_no_pit_leak() -> None:
    state = contradiction()
    fake = Scripted(lambda _: [])
    ResearchAgent(fake, LocalBudget(), checkpoint, 1).run(state)
    for payload in fake.requests:
        task = payload["task"]
        contract = payload["output_contract"]
        assert set(contract["factor_key"]) == FACTORS[task]
        assert set(contract["direction"]) == {"HOME", "AWAY", "NEUTRAL", "UNCLEAR"}
        assert set(contract["confidence"]) == {"HIGH", "MEDIUM", "LOW", "UNKNOWN"}
        assert "current_lineup" in contract["missing_fields"]
        assert {Analysis.model_validate(ex).kind for ex in contract[
            "examples_only_never_cite_ids"
        ]} == {"FACT", "INFERENCE", "UNKNOWN"}
    squad = next(p for p in fake.requests if p["task"] == "SQUAD")
    combo, = squad["eligible_combinations"]["AVAILABILITY_CONFLICT"]
    assert combo == {"support_rows": [2], "counter_rows": [1], "direction": ["UNCLEAR"]}
    assert not next(p for p in fake.requests if p["task"] == "TACTICS")["eligible_combinations"]


def test_synthesis_uses_unselected_admitted_evidence_when_specialist_fails() -> None:
    data = input_for()
    form, future = data.evidence
    ranks = tuple(Evidence(
        id=uuid4(), factor="RANK", source="table", observed_at=form.observed_at,
        available_at=form.available_at, team=team, values={"value": value}, classification="FACT",
    ) for team, value in (("HOME", 4), ("AWAY", 12)))
    state = data.model_copy(update={"evidence": (*data.evidence, *ranks)})
    conclusion = {
        "factor_key": "RANK", "kind": "INFERENCE", "mechanism": "RANK_EDGE", "direction": "HOME",
        "confidence": "LOW", "evidence_refs": [str(row.id) for row in ranks],
    }

    def reply(prompt: dict[str, Any]) -> list[dict[str, Any]]:
        if prompt["task"] != "SYNTHESIS":
            return [{"mechanism": "invalid"}]
        assert {row["id"] for row in prompt["evidence"]} == {str(row.id) for row in (form, *ranks)}
        assert all(row["quality"] == "STRUCTURE_INVALID" and row["verified"] == []
                   for row in prompt["specialists"])
        assert str(future.id) not in json.dumps(prompt)
        return [conclusion]

    result = ResearchAgent(Scripted(reply), LocalBudget(), checkpoint, 1).run(state)[-1]
    assert result.quality == "VALIDATED"
    claim, = result.analyses
    assert verify(claim, resolve(state, "SYNTHESIS"), "SYNTHESIS", state, result.model)


@pytest.mark.parametrize("mode", ["success", "budget", "wrong_reference", "duplicate", "disabled"])
def test_one_scoped_repair_within_budget_preserves_good_claims(mode: str) -> None:
    state = input_for()
    accepted = fact(str(state.evidence[0].id))

    class Budget(LocalBudget):
        def reserve(self, _inputs: object, _attempt: int, node: str, *_: object) -> UUID:
            if (mode == "budget" and node == "FORM"
                    and any(row[0] == "P3_CLAIM_SCHEMA" for row in self.history)):
                raise InputError("P3_DAILY_BUDGET_EXHAUSTED")
            return uuid4()

    def reply(prompt: dict[str, Any]) -> list[dict[str, Any]]:
        if prompt["task"] != "FORM":
            return []
        if "repair" not in prompt:
            return [accepted, accepted | {"kind": "PRIVATE_ECHO"}]
        assert "PRIVATE_ECHO" not in json.dumps(prompt)
        assert prompt["repair"]["issues"][0]["index"] == 1
        if mode == "wrong_reference":
            return [fact(str(state.evidence[1].id))]
        return [accepted] if mode == "duplicate" else [unknown()]

    budget = Budget()
    budget.config = budget.config.model_copy(
        update={"structured_repair_enabled": mode != "disabled"},
    )
    fake = Scripted(reply)
    node = ResearchAgent(fake, budget, checkpoint, 1).run(state)[0]
    assert node.analyses[0] == Analysis.model_validate(accepted)
    attempts = [p for p in fake.requests if p["task"] == "FORM"]
    if mode == "success":
        assert node.error is None and node.repair == "SUCCEEDED" and len(node.analyses) == 2
        assert node.quality == "EVIDENCE_INSUFFICIENT"
        assert len(attempts) == 2
    else:
        assert node.error == "P3_CLAIM_SCHEMA" and len(node.analyses) == 1
        assert node.repair == {"budget": "BLOCKED", "disabled": None}.get(mode, "FAILED")
        assert len(attempts) == (1 if mode in {"budget", "disabled"} else 2)
    assert node.diagnostics[0].stage == "INITIAL"


def test_missing_evidence_report_is_distinct_from_model_failure() -> None:
    def replies(prompt: dict[str, Any]) -> list[dict[str, Any]]:
        if prompt["task"] == "SQUAD":
            assert not prompt["evidence"]
            return [unknown("LINEUP", "current_lineup")]
        if prompt["task"] == "TACTICS":
            raise ProviderFault("P3_PROVIDER_HTTP_422")
        return []

    result = ResearchAgent(Scripted(replies), LocalBudget(), checkpoint, 1).run(input_for())
    assert result[1].quality == "EVIDENCE_INSUFFICIENT"
    assert result[1].analyses[0].missing_fields == ("current_lineup",)
    assert result[2].quality == "CALL_FAILED" and result[2].error == "P3_PROVIDER_HTTP_422"
