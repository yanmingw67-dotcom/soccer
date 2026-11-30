import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from test_p3_contracts import LocalBudget, checkpoint

from backend.app.ingest.contracts import InputError, Namespace
from backend.app.p3.agent import FakeProvider, ResearchAgent
from backend.app.p3.analysis import Analysis, resolve, verify
from backend.app.p3.evidence import AgentInput, Evidence


def contradiction() -> AgentInput:
    now, player = datetime.now(UTC), uuid4()
    refs = tuple(Evidence.model_validate({
        "id": uuid4(), "observed_at": now, "available_at": now, "source": source,
        "player": player, "team": "HOME", "factor": factor,
        "classification": "INFERENCE", "values": {"value": value},
    }) for source, factor, value in (
        ("club-note", "LINEUP", "EXPECTED_STARTER"),
        ("partner-report", "INJURY", "REPORTED_ABSENT"),
    ))
    return AgentInput(run_id=uuid4(), match_id=uuid4(), cutoff=now, namespace=Namespace.TEST,
                      deadline=now + timedelta(minutes=5), evidence=refs)


def test_contradiction_creates_hypothesis_and_alternative_in_langgraph() -> None:
    inputs = contradiction()
    nodes = ResearchAgent(FakeProvider(), LocalBudget(), checkpoint, 1).run(inputs)
    squad = next(node for node in nodes if node.node == "SQUAD")
    claim = squad.analyses[0]
    assert claim.mechanism == "AVAILABILITY_CONFLICT" and claim.direction == "UNCLEAR"
    accepted = verify(claim, resolve(inputs, "SQUAD"), "SQUAD", inputs, squad.model)
    assert "存在冲突" in accepted["statement"]
    assert "不同发布口径" in accepted["rationale"]
    assert accepted["evidence_refs"] == [str(inputs.evidence[1].id)]
    assert accepted["counter_evidence_refs"] == [str(inputs.evidence[0].id)]
    assert "verified_injury" in accepted["missing_fields"]
    assert any(claim.mechanism == "AVAILABILITY_CONFLICT" for claim in nodes[-1].analyses)


@pytest.mark.parametrize("defect", ["mismatched_fact", "invented_direction", "wrong_player"])
def test_existing_evidence_ids_cannot_support_wrong_claim(defect: str) -> None:
    inputs = contradiction()
    claim = Analysis(
        kind="INFERENCE", mechanism="AVAILABILITY_CONFLICT", factor_key="INJURY",
        evidence_refs=(inputs.evidence[1].id,), counter_evidence_refs=(inputs.evidence[0].id,),
        confidence="LOW", direction="UNCLEAR",
    )
    allowed = resolve(inputs, "SQUAD")
    if defect == "mismatched_fact":
        claim = claim.model_copy(update={
            "kind": "FACT", "mechanism": "OBSERVATION", "direction": "NEUTRAL",
            "counter_evidence_refs": (),
        })
    elif defect == "invented_direction":
        claim = claim.model_copy(update={"direction": "HOME"})
    else:
        first = inputs.evidence[0]
        allowed[first.id] = first.model_copy(update={"player": uuid4()})
    with pytest.raises(InputError, match="P3_CLAIM_UNSUPPORTED"):
        verify(claim, allowed, "SQUAD", inputs, "TEST")


def test_provider_cannot_publish_unstructured_conclusion() -> None:
    class Injected(FakeProvider):
        def complete(self, prompt: str) -> tuple[str, int, int]:
            return json.dumps({
                "analyses": [{"statement": "已赢球", "probabilities": {"HOME": 1}}],
                "tool": {"name": "execute"},
            }), 1, 1

    nodes = ResearchAgent(Injected(), LocalBudget(), checkpoint, 1).run(contradiction())
    assert all(node.error == "P3_CLAIM_SCHEMA" and not node.analyses for node in nodes)
