import math
from copy import deepcopy
from dataclasses import asdict
from pathlib import Path
from typing import Any, Never

import pytest

from backend.app.evaluation.frozen import score_frozen
from backend.app.experiments.manifest import validate_manifest
from backend.app.experiments.results import summarize
from backend.app.ingest.contracts import InputError, Namespace
from backend.app.modeling.distribution import ScoreDistribution


def test_r03_old_grid_and_tail_ignore_changed_generator(monkeypatch: pytest.MonkeyPatch) -> None:
    dist = ScoreDistribution.build("B2", "B2", "p2-baselines-v1", 1.5, 1.1, -0.08)
    old = {"distribution": asdict(dist) | {"derived": dist.summary()}}
    tail = (150, 2)
    expected_tail = -dist.log_probability(*tail)

    def changed(*_: Any, **__: Any) -> Never:
        raise AssertionError("the current generation algorithm was called")

    monkeypatch.setattr(ScoreDistribution, "build", changed)
    monkeypatch.setattr(ScoreDistribution, "summary", changed)
    monkeypatch.setattr(ScoreDistribution, "log_probability", changed)
    metrics, category = score_frozen(old, 1, 0)
    assert metrics["nll"] == -math.log(dist.grid[1][0])
    assert category == 0
    assert score_frozen(old, *tail)[0]["nll"] == pytest.approx(expected_tail)
    unsupported = deepcopy(old)
    unsupported["distribution"]["parameter_version"] = "unregistered"
    with pytest.raises(InputError, match="EVALUATION_DISTRIBUTION_VERSION_UNSUPPORTED"):
        score_frozen(unsupported, 1, 0)
    with pytest.raises(InputError, match="EVALUATION_DISTRIBUTION_VERSION_UNSUPPORTED"):
        score_frozen(dict(old, distribution_contract="unregistered"), *tail)


def test_r05_denominators_with_one_failure_fallback_and_unlabelled_items() -> None:
    families = ("B0", "B1", "B2")

    def valid(family: str, value: float) -> dict[str, Any]:
        return {
            "prediction_id": family,
            "effective_family": family,
            "metrics": {"nll": value},
            "cold_start": False,
            "wdl": [0.5, 0.3, 0.2],
            "actual_wdl": 0,
        }

    one = {f: valid(f, 1.0 + i) for i, f in enumerate(families)}
    two = {"B0": valid("B0", 3), "B1": {"error_code": "FIT_FAILED"}, "B2": valid("B2", 6)}
    three = {f: valid(f, 8 + i) for i, f in enumerate(families)}
    three["B2"]["effective_family"] = "B1"
    four = {
        f: {k: v for k, v in valid(f, 0).items() if k != "metrics"}
        | {"error_code": "EVALUATION_LABEL_NOT_OBSERVED"}
        for f in families
    }
    items = [{"models": v, "iso_week": str(i)} for i, v in enumerate((one, two, three, four))]
    result = summarize(items, {"minimum_blocks": 8, "replicates": 50}, 72189)
    b2 = result["models"]["B2"]
    assert b2["archive_denominator"] == 4
    assert b2["predicted"] == 4 and b2["scored"] == 3 and b2["fallback"] == 1
    assert b2["three_model_common"]["n"] == 2
    assert b2["three_model_common"]["scores"]["nll"] == 6.5
    assert b2["three_model_native_common"]["n"] == 1
    assert b2["three_model_native_common"]["scores"]["nll"] == 3
    assert result["paired"][1]["n"] == 3 and result["paired_native"][1]["n"] == 2
    assert result["models"]["B1"]["failure_codes"] == {
        "FIT_FAILED": 1,
        "EVALUATION_LABEL_NOT_OBSERVED": 1,
    }


@pytest.mark.parametrize(
    ("bad", "error"),
    [
        ("duplicate", "BACKTEST_INVALID_WINDOW_ID"),
        ("overlap", "BACKTEST_OVERLAPPING_OR_UNORDERED_WINDOWS"),
        ("asof", "BACKTEST_AS_OF_BEFORE_WINDOWS"),
        ("policy", "BACKTEST_POLICY_NOT_APPROVED"),
        ("seed", "BACKTEST_CONFIG_NOT_PREREGISTERED"),
        ("mode", "BACKTEST_CONFIG_NOT_PREREGISTERED"),
    ],
)
def test_r05_preregistered_manifest_rejects_invalid_config(bad: str, error: str) -> None:
    import json

    path = Path("docs/experiments/p2-bundesliga-manifest.json")
    data = json.loads(path.read_bytes())
    assert "Bundesliga" in data["cohort"]
    validate_manifest(data, Namespace.REAL)
    if bad == "duplicate":
        data["windows"][1]["id"] = data["windows"][0]["id"]
    elif bad == "overlap":
        data["windows"][0]["end"] = data["windows"][1]["start"]
    elif bad == "asof":
        data["label_as_of"] = "2024-12-01T00:00:00Z"
    elif bad == "policy":
        data["policies"].append("p1-v1")
    elif bad == "seed":
        data["seed"] += 1
    else:
        data["mode"] = "LIVE"
    with pytest.raises(InputError, match=error):
        validate_manifest(data, Namespace.REAL)
