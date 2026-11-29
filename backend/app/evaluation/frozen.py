"""Scoring contract for P2's persisted distributions, independent of model generation."""

import math
from typing import Any

from backend.app.ingest.contracts import InputError

DISTRIBUTION_CONTRACT = "p2-joint-poisson-dc-v1"
LEGACY_PARAMETER_VERSION = "p2-baselines-v1"


def frozen_contract(payload: dict[str, Any]) -> str:
    distribution = payload["distribution"]
    contract = payload.get("distribution_contract")
    if contract is None and distribution.get("parameter_version") == LEGACY_PARAMETER_VERSION:
        # Historical P2 rows predate the explicit contract discriminator.
        contract = DISTRIBUTION_CONTRACT
    if contract != DISTRIBUTION_CONTRACT:
        raise InputError("EVALUATION_DISTRIBUTION_VERSION_UNSUPPORTED")
    return DISTRIBUTION_CONTRACT


def _tail_logpmf(home: int, away: int, home_rate: float, away_rate: float) -> float:
    # A v1 grid includes all four DC cells. Every omitted cell is independent Poisson.
    try:
        value = (
            home * math.log(home_rate)
            - home_rate
            - math.lgamma(home + 1)
            + away * math.log(away_rate)
            - away_rate
            - math.lgamma(away + 1)
        )
    except (ValueError, OverflowError):
        raise InputError("EVALUATION_LOGPMF_OUT_OF_RANGE") from None
    if not math.isfinite(value):
        raise InputError("EVALUATION_LOGPMF_OUT_OF_RANGE")
    return value


def score_frozen(payload: dict[str, Any], home: int, away: int) -> tuple[dict[str, float], int]:
    frozen_contract(payload)
    if type(home) is not int or type(away) is not int or min(home, away) < 0:
        raise InputError("EVALUATION_INVALID_SCORE")
    distribution = payload["distribution"]
    grid = distribution["grid"]
    if len(grid) < 2 or any(len(row) != len(grid) for row in grid):
        raise InputError("EVALUATION_INVALID_FROZEN_GRID")
    hr, ar = distribution["home_rate"], distribution["away_rate"]
    if home < len(grid) and away < len(grid):
        probability = grid[home][away]
        if not math.isfinite(probability) or not 0 < probability <= 1:
            raise InputError("EVALUATION_INVALID_FROZEN_CELL")
        nll = -math.log(probability)
    else:
        nll = -_tail_logpmf(home, away, hr, ar)
    derived = distribution["derived"]
    wdl = derived["wdl_home_draw_away"]
    top = [(h, a) for h, a, _ in derived["top_scores"]]
    category = 0 if home > away else 2 if home < away else 1
    if (
        len(wdl) != 3
        or not all(math.isfinite(p) and 0 <= p <= 1 for p in wdl)
        or abs(sum(wdl) - 1) > 1e-8
        or wdl[category] == 0
    ):
        raise InputError("EVALUATION_INVALID_FROZEN_WDL")
    return {
        "nll": nll,
        "wdl_log_loss": -math.log(wdl[category]),
        "brier": sum((p - (i == category)) ** 2 for i, p in enumerate(wdl)),
        "wdl_accuracy": float(wdl.index(max(wdl)) == category),
        **{f"top{k}": float((home, away) in top[:k]) for k in (1, 3, 5)},
        "home_mae": abs(hr - home),
        "away_mae": abs(ar - away),
        "total_mae": abs(hr + ar - home - away),
    }, category
