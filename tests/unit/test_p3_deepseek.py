"""DeepSeek Flash contract tests with synthetic HTTP responses and no external requests."""

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr
from test_p3_contracts import LocalBudget, checkpoint, input_for

from backend.app.ingest.contracts import InputError, Namespace
from backend.app.p3.agent import (
    DeepSeekFlashProvider,
    FakeProvider,
    ProviderFault,
    ResearchAgent,
    provider,
)
from backend.app.p3.config import P3Settings


def flash_config(**settings: Any) -> P3Settings:
    return P3Settings.model_validate({
        "namespace": Namespace.REAL, "model_protocol": "deepseek", "model_enabled": True,
        "model_id": "deepseek-flash", "model_key": SecretStr("synthetic-test"),
        "model_host": "api.deepseek.com", "model_url": "https://api.deepseek.com/chat/completions",
        "model_approval": "synthetic operator approval", "daily_tokens": 120000,
        "daily_calls": 8, "daily_cost_micros": 21600, "call_cost_micros": 2700,
        "deepseek_input_micros_per_million": 300000, "deepseek_output_micros_per_million": 1200000,
    } | settings)


@pytest.mark.parametrize("thinking", [False, True])
def test_deepseek_native_options_and_totals(
    monkeypatch: pytest.MonkeyPatch, thinking: bool,
) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert request.url == "https://api.deepseek.com/chat/completions"
        assert request.headers["Authorization"] == "Bearer synthetic-test"
        assert body["model"] == "deepseek-flash" and body["max_tokens"] == 750
        assert body["thinking"] == {"type": "enabled" if thinking else "disabled"}
        assert body["response_format"] == {"type": "json_object"}
        assert '{"analyses":' in body["messages"][0]["content"]
        assert not {"max_completion_tokens", "tools"}.intersection(body)
        return httpx.Response(200, json={
            "choices": [{"finish_reason": "stop", "message": {
                "content": '{"analyses":[]}', "reasoning_content": "synthetic internal text",
            }}],
            "usage": {"prompt_tokens": 100, "completion_tokens": 35,
                      "prompt_cache_hit_tokens": 40, "prompt_cache_miss_tokens": 60,
                      "completion_tokens_details": {"reasoning_tokens": 30}},
        })

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **opts: client(
        transport=httpx.MockTransport(respond), **opts,
    ))
    service = provider(flash_config(deepseek_thinking=thinking))
    assert isinstance(service, DeepSeekFlashProvider)
    assert service.complete("{}") == ('{"analyses":[]}', 100, 35)


@pytest.mark.parametrize(("reason", "content", "usage", "outcome", "retry"), [
    ("length", "{}", 3, "P3_PROVIDER_TRUNCATED", False),
    ("content_filter", None, 3, "P3_PROVIDER_CONTENT_FILTERED", False),
    ("tool_calls", "{}", 3, "P3_PROVIDER_RESPONSE", False),
    ("aborted", None, 3, "P3_PROVIDER_TRANSIENT", True),
    ("insufficient_system_resource", None, 3, "P3_PROVIDER_TRANSIENT", True),
    ("stop", "   ", 3, "P3_PROVIDER_EMPTY_JSON", True),
    ("stop", "{}", None, "P3_PROVIDER_USAGE_UNKNOWN", False),
    ("stop", "{}", 751, "P3_PROVIDER_USAGE_LIMIT", False),
])
def test_deepseek_faults_preserve_usage(
    monkeypatch: pytest.MonkeyPatch, reason: str, content: str | None, usage: int | None,
    outcome: str, retry: bool,
) -> None:
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **opts: client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={
            "choices": [{"finish_reason": reason, "message": {"content": content}}],
            "usage": {"prompt_tokens": 13, "completion_tokens": usage},
        })), **opts,
    ))
    with pytest.raises(ProviderFault, match=outcome) as fault:
        provider(flash_config()).complete("{}")
    assert fault.value.retryable is retry
    assert (fault.value.input_tokens, fault.value.output_tokens) == (13, usage)


def test_deepseek_network_timeout_is_bounded_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    def timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("synthetic timeout", request=request)

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **opts: client(
        transport=httpx.MockTransport(timeout), **opts,
    ))
    with pytest.raises(ProviderFault, match="P3_PROVIDER_TIMEOUT") as fault:
        provider(flash_config()).complete("{}")
    assert fault.value.retryable and fault.value.output_tokens is None


def test_deepseek_approval_worst_case_cost_and_namespace() -> None:
    with pytest.raises(InputError, match="P3_PROVIDER_NOT_AUTHORIZED"):
        provider(flash_config(model_approval=""))
    with pytest.raises(InputError, match="P3_DEEPSEEK_CONFIGURATION_INVALID"):
        provider(flash_config(call_cost_micros=2699))
    with pytest.raises(InputError, match="P3_DEEPSEEK_CONFIGURATION_INVALID"):
        provider(flash_config(model_url="https://api.deepseek.com/other"))
    assert isinstance(provider(flash_config(namespace=Namespace.TEST)), FakeProvider)


@pytest.mark.parametrize(("status", "expected_calls"), [(401, 1), (403, 1), (402, 1), (422, 4)])
def test_live_provider_preserves_http_status_and_stops_on_global_failure(
    monkeypatch: pytest.MonkeyPatch, status: int, expected_calls: int,
) -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, json={"error": {"message": "untrusted echo"}})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **opts: client(
        transport=httpx.MockTransport(respond), **opts,
    ))
    budget = LocalBudget()
    state = input_for().model_copy(update={"namespace": Namespace.REAL})
    nodes = ResearchAgent(provider(flash_config()), budget, checkpoint, 1).run(state)
    assert len(requests) == expected_calls
    assert {row.error for row in nodes} == {f"P3_PROVIDER_HTTP_{status}"}
    assert budget.history == [(f"P3_PROVIDER_HTTP_{status}", None, None)] * expected_calls
