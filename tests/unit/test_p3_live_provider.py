"""Offline test of the HTTP completion boundary through the research graph."""

import httpx
import pytest
from pydantic import SecretStr
from test_p3_contracts import LocalBudget, checkpoint, input_for

from backend.app.ingest.contracts import Namespace
from backend.app.p3.agent import OpenAICompatibleProvider, ResearchAgent
from backend.app.p3.config import P3Settings


@pytest.mark.parametrize(("finish_reason", "outcome"), [
    ("stop", "OK"),
    ("length", "P3_PROVIDER_TRUNCATED"),
    ("content_filter", "P3_PROVIDER_CONTENT_FILTERED"),
    ("tool_calls", "P3_PROVIDER_RESPONSE"),
    (None, "P3_PROVIDER_RESPONSE"),
])
def test_completion_reason_and_usage(
    monkeypatch: pytest.MonkeyPatch, finish_reason: str | None, outcome: str,
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"analyses":[]}'},
                         "finish_reason": finish_reason}],
            "usage": {"prompt_tokens": 13, "completion_tokens": 5},
        })

    original = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: original(
        transport=httpx.MockTransport(respond), **kw,
    ))
    config = P3Settings(
        namespace=Namespace.REAL, model_enabled=True, model_id="test-model",
        model_host="api.example.net", model_url="https://api.example.net/v1/chat/completions",
        model_key=SecretStr("test-key"), model_approval="offline-http-contract",
        daily_tokens=30000, daily_calls=8, daily_cost_micros=100, call_cost_micros=5,
    )
    budget = LocalBudget()
    nodes = ResearchAgent(OpenAICompatibleProvider(config), budget, checkpoint, 1).run(
        input_for().model_copy(update={"namespace": Namespace.REAL}),
    )

    assert len(requests) == 4
    assert all(node.error == (None if outcome == "OK" else outcome) for node in nodes)
    assert budget.history == [(outcome, 13, 5)] * 4
