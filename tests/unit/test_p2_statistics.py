import math
from pathlib import Path
from typing import Never

import numpy as np
import pytest

from backend.app.experiments.results import paired, summarize
from backend.app.features.training import PublicationCatalog
from backend.app.ingest.contracts import InputError
from backend.app.modeling import baselines
from backend.app.modeling.baselines import Family, Observation, fit_forecast
from backend.app.modeling.distribution import ScoreDistribution


def test_m01_poisson_exact_cells() -> None:
    dist = ScoreDistribution.build("B0", "B0", "test", 1.5, 1.0)
    for h, a, scale in ((0, 0, 1), (1, 0, 1.5), (1, 1, 1.5)):
        assert dist.grid[h][a] == pytest.approx(math.exp(-2.5) * scale, abs=1e-10)


def test_m02_dc_reduction_legal_and_illegal_tau() -> None:
    base = ScoreDistribution.build("B0", "B0", "test", 1.5, 1)
    assert ScoreDistribution.build("B2", "B2", "test", 1.5, 1, 0).grid == base.grid
    dc = ScoreDistribution.build("B2", "B2", "test", 1.5, 1, -0.1)
    for h, a, factor in ((0, 0, 1.15), (0, 1, 0.85), (1, 0, 0.9), (1, 1, 1.1), (2, 3, 1)):
        assert dc.grid[h][a] == pytest.approx(base.grid[h][a] * factor, abs=1e-12)
        assert math.exp(dc.log_probability(h, a)) == pytest.approx(dc.grid[h][a], abs=1e-12)
    with pytest.raises(InputError, match="MODEL_INVALID_DC_CORRECTION"):
        ScoreDistribution.build("B2", "B2", "test", 1.5, 1, -0.7)


@pytest.mark.parametrize("h,a", [(1e-9, 1e-9), (0.001, 3), (25, 25), (2, 24), (3.3, 2.0)])
def test_m03_m04_tails_grid_and_derived(h: float, a: float) -> None:
    dist = ScoreDistribution.build("B0", "B0", "test", h, a)
    d = dist.summary()
    assert dist.tail_mass < 1e-10 and d["grid_plus_tail_error"] < 1e-8
    grid = np.array(dist.grid)
    assert np.isfinite(grid).all() and (grid >= 0).all()
    assert math.isfinite(dist.score(92, 91)["nll"])
    wdl = np.array([np.tril(grid, -1).sum(), np.trace(grid), np.triu(grid, 1).sum()])
    assert d["wdl_home_draw_away"] == pytest.approx(wdl, abs=1e-10)
    assert d["btts"] == pytest.approx(grid[1:, 1:].sum(), abs=1e-10)
    for k, val in d["other_scores"].items():
        assert val == pytest.approx(1 - sum(q[2] for q in d["top_scores"][: int(k)]))
    assert sum(d["total_goals"]) + d["total_tail"] == pytest.approx(1, abs=1e-8)


@pytest.mark.parametrize("rate", [0, -3, float("nan"), float("inf"), 26])
def test_m03_reject_invalid_model_rates(rate: float) -> None:
    with pytest.raises(InputError, match="MODEL_INVALID_RATE"):
        ScoreDistribution.build("B0", "B0", "test", rate, 2)


def fixtures() -> tuple[Observation, ...]:
    rng = np.random.default_rng(981)
    return tuple(
        Observation(str(home), str(away), int(rng.poisson(1.7)), int(rng.poisson(1.1)), day)
        for day in range(5, 20)
        for home in range(5)
        for away in range(5)
        if home != away
    )


@pytest.mark.parametrize("family", ["B1", "B2"])
def test_m05_rep01_competition_fit_is_centered_and_repeatable(family: Family) -> None:
    data = fixtures()
    fit, dist = fit_forecast(family, data, "0", "1", None)
    other, repeat = fit_forecast(family, data, "0", "1", None)
    assert fit.effective == family and fit.artifact["state"] == "CONVERGED"
    assert fit.artifact["iterations"] > 0
    assert fit.artifact["centered_sums"] == pytest.approx([0, 0], abs=1e-12)
    assert fit.artifact == other.artifact
    assert np.max(np.abs(np.array(dist.grid) - np.array(repeat.grid))) <= 1e-8


def test_m06_cold_start_zero_small_and_neutral() -> None:
    for data in ((), fixtures()[:7], (Observation("0", "1", 0, 0, 30),) * 100):
        fit, dist = fit_forecast("B2", data, "0", "new", True)
        assert fit.effective == "B0" and len(fit.fallback) == 2
        assert math.isfinite(dist.home_rate) and dist.home_rate == dist.away_rate > 0
    _, traditional = fit_forecast("B0", (), "0", "1", None)
    assert traditional.home_rate != traditional.away_rate


@pytest.mark.parametrize("failure", ["exception", "illegal"])
def test_m07_optimizer_failures_are_labeled(monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    original = baselines.optimize

    def fail(data: tuple[Observation, ...], family: Family) -> dict[str, object]:
        if family == "B2":
            if failure == "exception":
                raise RuntimeError("test")
            return {**original(data, family), "rho": 4.0}
        return original(data, family)

    monkeypatch.setattr(baselines, "optimize", fail)
    fit, _ = fit_forecast("B2", fixtures(), "0", "1", False)
    assert fit.requested == "B2" and fit.effective == "B1"
    assert len(fit.fallback) == 1 and fit.fallback[0].startswith("B2:")


def test_m07_optimizer_nonconvergence_is_labeled(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*args: object, **kwargs: object) -> Never:
        raise InputError("B1_OPTIMIZATION_NOT_CONVERGED")

    monkeypatch.setattr(baselines, "optimize", fail)
    fit, _ = fit_forecast("B1", fixtures(), "0", "1", False)
    assert fit.requested == "B1" and fit.effective == "B0"
    assert fit.fallback == ("B1:B1_OPTIMIZATION_NOT_CONVERGED",)


def test_e01_hand_scoring_and_tie_break() -> None:
    dist = ScoreDistribution.build("B0", "B0", "test", 1, 1)
    metrics = dist.score(0, 0)
    p = dist.summary()["wdl_home_draw_away"]
    assert metrics["nll"] == pytest.approx(2)
    assert metrics["brier"] == pytest.approx(p[0] ** 2 + (1 - p[1]) ** 2 + p[2] ** 2)
    assert metrics["wdl_log_loss"] == pytest.approx(-math.log(p[1]))
    assert metrics["total_mae"] == 2 and metrics["home_mae"] == metrics["away_mae"] == 1
    assert [(h, a) for h, a, _ in dist.summary()["top_scores"][:4]] == [
        (0, 0),
        (0, 1),
        (1, 0),
        (1, 1),
    ]
    assert metrics["top1"] == 1


def test_e02_e04_paired_coverage_native_and_bootstrap() -> None:
    spec = {"minimum_blocks": 8, "replicates": 200}
    queue = [
        {
            "iso_week": str(i),
            "models": {
                family: {
                    "metrics": {"nll": base},
                    "effective_family": family,
                    "wdl": (0.5, 0.3, 0.2),
                    "actual_wdl": 0,
                    "cold_start": False,
                    "prediction_id": family,
                }
                for family, base in (("B0", 2.0), ("B1", 1.6 + i / 10), ("B2", 2.0))
            },
        }
        for i in range(10)
    ]
    queue[2]["models"]["B2"]["effective_family"] = "B1"  # type: ignore[index]
    queue.append({"iso_week": "11", "models": {}, "error_code": "NO_SCHEDULE"})
    a = paired(queue, "B0", "B1", spec, 42, False)
    assert a == paired(queue, "B0", "B1", spec, 42, False) and a["ci95"] is not None
    assert paired(queue[:3], "B0", "B1", spec, 42, False)["ci95"] is None
    summary = summarize(queue, spec, 42)
    assert summary["archive"] == 11 and summary["common_scored"] == 10
    assert summary["native_common_scored"] == 9 and summary["models"]["B2"]["fallback"] == 1


def test_d01_catalog_rejects_altered_receipt(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    original = Path("docs/sources/p2-public-push-receipts.json").read_text()
    path.write_text(original.replace("2024-08-28T10:00:12Z", "2024-08-28T10:00:13Z"))
    with pytest.raises(InputError, match="PIT_INVALID_PUBLICATION_CATALOG"):
        PublicationCatalog.load(path)


def test_t06_txt_scopes_crossyear_calendar_and_unresolved_records() -> None:
    from scripts.p2_football_txt import read_scores

    source = """
    ▪ Matchday 1
    Fri Aug 18 2023
    18:00  Team City                  2-0 (0-0)  County FC
    ▪ Matchday 2
    Sat Jan 13
    19:00  County FC                v Team City             1-1 (0-0)
    ▪ Matchday 3
    Sat May 20
    14:00  Team City                v County FC             5-0 (5-0)
    ▪ Final
    Sat May 25
    16:00  Team City                v County FC             1-0 (1-0)
    """
    actual, rejected = read_scores(source.encode(), "2023-24", 2)
    assert actual == [
        ("2023-08-18", "Team City", "County FC", 2, 0),
        ("2024-01-13", "County FC", "Team City", 1, 1),
    ]
    assert rejected == {"non_regular_stage_headers": 2}
    yearly, _ = read_scores("▪ Matchday 1\nMon Apr 10\nAFC  1-0  BFC\n".encode(), "2023", 2)
    assert yearly[0][0] == "2023-04-10"
