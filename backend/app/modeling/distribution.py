"""Score probabilities and scoring from a single Poisson or Dixon–Coles law."""

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.stats import poisson, skellam  # type: ignore[import-untyped]

from backend.app.ingest.contracts import InputError

TAIL_LIMIT = 1e-10
MAX_RATE = 25.0
MASS_TOLERANCE = 1e-8


def corrections(home: float, away: float, rho: float) -> tuple[float, float, float, float]:
    return 1 - home * away * rho, 1 + home * rho, 1 + away * rho, 1 - rho


@dataclass(frozen=True, slots=True)
class ScoreDistribution:
    requested_family: str
    effective_family: str
    parameter_version: str
    home_rate: float
    away_rate: float
    rho: float
    grid: tuple[tuple[float, ...], ...]
    tail_mass: float

    @classmethod
    def build(
        cls,
        requested: str,
        effective: str,
        version: str,
        home: float,
        away: float,
        rho: float = 0,
    ) -> "ScoreDistribution":
        if not all(math.isfinite(rate) and 0 < rate <= MAX_RATE for rate in (home, away)):
            raise InputError("MODEL_INVALID_RATE")
        tau = corrections(home, away, rho)
        if not all(math.isfinite(t) and t >= 1e-8 for t in tau):
            raise InputError("MODEL_INVALID_DC_CORRECTION")
        n = max(5, math.ceil(max(home, away)))
        while n <= 128:
            th, ta = float(poisson.sf(n, home)), float(poisson.sf(n, away))
            tail = th + ta - th * ta
            if tail < TAIL_LIMIT:
                break
            n += 1
        else:
            raise InputError("MODEL_GRID_BOUND")
        support = np.arange(n + 1)
        grid = np.outer(poisson.pmf(support, home), poisson.pmf(support, away))
        grid[:2, :2] *= np.asarray(tau).reshape(2, 2)
        if (
            not np.isfinite(grid).all()
            or np.any(grid < 0)
            or abs(float(grid.sum()) + tail - 1) > MASS_TOLERANCE
        ):
            raise InputError("MODEL_INVALID_MASS")
        return cls(
            requested,
            effective,
            version,
            home,
            away,
            rho,
            tuple(tuple(float(p) for p in row) for row in grid),
            tail,
        )

    def log_probability(self, home: int, away: int) -> float:
        if type(home) is not int or type(away) is not int or min(home, away) < 0:
            raise InputError("EVALUATION_INVALID_SCORE")
        adjust = (
            corrections(self.home_rate, self.away_rate, self.rho)[2 * home + away]
            if home <= 1 and away <= 1
            else 1.0
        )
        result = float(poisson.logpmf(home, self.home_rate) + poisson.logpmf(away, self.away_rate))
        if not math.isfinite(result):
            raise InputError("EVALUATION_LOGPMF_OUT_OF_RANGE")
        return result + math.log(adjust)

    def summary(self) -> dict[str, Any]:
        home, away = self.home_rate, self.away_rate
        delta = math.exp(-home - away) * home * away * self.rho
        independent_wdl = (
            float(skellam.sf(0, home, away)),
            float(skellam.pmf(0, home, away)),
            float(skellam.cdf(-1, home, away)),
        )
        # Sum the checked grid when a numerical Skellam implementation underflows.
        wdl = tuple(x + y for x, y in zip(independent_wdl, (delta, -2 * delta, delta), strict=True))
        if any(not math.isfinite(x) or x < 0 for x in wdl) or abs(sum(wdl) - 1) > MASS_TOLERANCE:
            wdl = tuple(
                math.fsum(
                    p
                    for h, row in enumerate(self.grid)
                    for a, p in enumerate(row)
                    if (0 if h > a else 2 if h < a else 1) == category
                )
                for category in range(3)
            )
        n = len(self.grid) - 1
        totals = [float(x) for x in poisson.pmf(np.arange(2 * n + 1), home + away)]
        totals[0] -= delta
        totals[1] += 2 * delta
        totals[2] -= delta
        total_tail = float(poisson.sf(2 * n, home + away))
        top = sorted(
            ((h, a, p) for h, row in enumerate(self.grid) for a, p in enumerate(row)),
            key=lambda x: (-x[2], x[0], x[1]),
        )[:5]
        # Every individual omitted cell is bounded by all omitted mass.
        if top[-1][2] <= self.tail_mass and self.tail_mass > 0:
            # The grid edge is beyond both Poisson modes. Bound a single omitted cell.
            outside = max(
                float(poisson.pmf(n + 1, home) * poisson.pmf(math.floor(away), away)),
                float(poisson.pmf(n + 1, away) * poisson.pmf(math.floor(home), home)),
            )
            if outside >= top[-1][2] and outside > 0:
                raise InputError("MODEL_INVALID_TOP_K")
        btts = -math.expm1(-home) * -math.expm1(-away) - delta
        if (
            not all(math.isfinite(p) and 0 <= p <= 1 for p in (*wdl, *totals, total_tail, btts))
            or abs(sum(wdl) - 1) > MASS_TOLERANCE
            or abs(sum(totals) + total_tail - 1) > MASS_TOLERANCE
        ):
            raise InputError("MODEL_INVALID_DERIVED_PROBABILITY")
        return {
            "wdl_home_draw_away": wdl,
            "total_goals": totals,
            "total_tail": total_tail,
            "btts": btts,
            "top_scores": top,
            "other_scores": {str(k): 1 - math.fsum(s[2] for s in top[:k]) for k in (1, 3, 5)},
            "expected_goals": (home, away),
            "grid_plus_tail_error": abs(math.fsum(map(math.fsum, self.grid)) + self.tail_mass - 1),
        }

    def score(self, home: int, away: int) -> dict[str, float]:
        nll = -self.log_probability(home, away)
        summary = self.summary()
        category = 0 if home > away else 2 if home < away else 1
        wdl = summary["wdl_home_draw_away"]
        # True WDL is positive. If the representation underflows, fail explicitly.
        if wdl[category] == 0:
            raise InputError("EVALUATION_WDL_UNDERFLOW")
        top = [(h, a) for h, a, _ in summary["top_scores"]]
        return {
            "nll": nll,
            "wdl_log_loss": -math.log(wdl[category]),
            "brier": sum((p - (i == category)) ** 2 for i, p in enumerate(wdl)),
            "wdl_accuracy": float(wdl.index(max(wdl)) == category),
            **{f"top{k}": float((home, away) in top[:k]) for k in (1, 3, 5)},
            "home_mae": abs(self.home_rate - home),
            "away_mae": abs(self.away_rate - away),
            "total_mae": abs(self.home_rate + self.away_rate - home - away),
        }
