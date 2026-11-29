"""Frozen engineering configurations for the three research models."""

import math
from collections import Counter
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from scipy.optimize import minimize  # type: ignore[import-untyped]
from scipy.special import gammaln  # type: ignore[import-untyped]

from backend.app.ingest.contracts import InputError
from backend.app.modeling.distribution import ScoreDistribution

Family = Literal["B0", "B1", "B2"]
Vector = NDArray[np.float64]
FAMILIES: tuple[Family, ...] = ("B0", "B1", "B2")
CONFIG = {
    "prior_home": 1.45,
    "prior_away": 1.15,
    "prior_matches": 8,
    "half_life_days": 180,
    "team_l2": 3,
    "league_l2": 1,
    "rho_l2": 10,
    "min_matches": 30,
    "min_team_matches": 4,
    "min_rate": 0.01,
    "max_rate": 4.5,
    "rho_min": -0.20,
    "rho_max": 0.045,
    "max_iterations": 200,
    "cold_start_shrink_matches": 6,
}
VERSION = "p2-baselines-v1"


@dataclass(frozen=True, slots=True)
class Observation:
    home: str
    away: str
    goals_home: int
    goals_away: int
    age_days: float
    neutral: bool | None = None


@dataclass(frozen=True, slots=True)
class Fit:
    requested: Family
    effective: Family
    artifact: dict[str, Any]
    diagnostics: dict[str, Any]
    fallback: tuple[str, ...] = ()

    def forecast(self, home: str, away: str, neutral: bool | None) -> ScoreDistribution:
        if self.effective == "B0":
            lh, la = self.artifact["rates"]
            if neutral is True:
                lh = la = (lh + la) / 2
        else:
            teams = self.artifact["teams"]
            ah, dh = teams.get(home, (0, 0))
            aa, da = teams.get(away, (0, 0))
            mu, advantage = self.artifact["league"]
            if not all(math.isfinite(v) for v in (ah, dh, aa, da, mu, advantage)):
                raise InputError("MODEL_INVALID_PARAMETERS")
            lh, la = (
                math.exp(min(math.log(CONFIG["max_rate"]), max(math.log(CONFIG["min_rate"]), x)))
                for x in (mu + (0 if neutral is True else advantage) + ah - da, mu + aa - dh)
            )
        return ScoreDistribution.build(
            self.requested, self.effective, VERSION, lh, la, self.artifact.get("rho", 0)
        )


def baseline(requested: Family, data: tuple[Observation, ...]) -> Fit:
    counts = len(data)
    host = sum(
        (m.goals_home + m.goals_away) / 2 if m.neutral is True else m.goals_home for m in data
    )
    guest = sum(
        (m.goals_home + m.goals_away) / 2 if m.neutral is True else m.goals_away for m in data
    )
    prior = CONFIG["prior_matches"]
    rates = [
        (obs + prior * CONFIG[key]) / (counts + prior)
        for obs, key in ((host, "prior_home"), (guest, "prior_away"))
    ]
    return Fit(
        requested,
        "B0",
        {"rates": rates},
        {
            "training_matches": counts,
            "raw_goal_means": [host / counts, guest / counts] if counts else None,
            "prior_matches": prior,
            "prior_only": not counts,
            "neutral_policy": "pool_known_neutral; apply listed_home when venue is unknown",
            "state": "SMOOTHED",
        },
    )


def optimize(data: tuple[Observation, ...], family: Family) -> dict[str, Any]:
    dc = family == "B2"
    counts = Counter(team for m in data for team in (m.home, m.away))
    names = sorted(counts)
    index = {name: idx for idx, name in enumerate(names)}
    n = len(names)
    home = np.array([index[m.home] for m in data])
    away = np.array([index[m.away] for m in data])
    x = np.array([m.goals_home for m in data])
    y = np.array([m.goals_away for m in data])
    advantage = np.array([m.neutral is not True for m in data], dtype=float)
    weights = np.exp2(-np.array([m.age_days for m in data]) / CONFIG["half_life_days"])
    constant = gammaln(x + 1) + gammaln(y + 1)
    shrink = np.array(
        [counts[name] / (counts[name] + CONFIG["cold_start_shrink_matches"]) for name in names]
    )
    low, high = math.log(CONFIG["min_rate"]), math.log(CONFIG["max_rate"])
    a_slice, d_slice = slice(2, n + 2), slice(n + 2, 2 * n + 2)
    zero_zero, zero_one = (x == 0) & (y == 0), (x == 0) & (y == 1)
    one_zero, one_one = (x == 1) & (y == 0), (x == 1) & (y == 1)

    def centered(values: Vector) -> Vector:
        scaled = values * shrink
        return np.asarray(scaled - scaled.mean(), dtype=np.float64)

    def objective(p: Vector) -> tuple[float, Vector]:
        attack, defense = centered(p[a_slice]), centered(p[d_slice])
        raw_h = p[0] + p[1] * advantage + attack[home] - defense[away]
        raw_a = p[0] + attack[away] - defense[home]
        h, a = np.clip(raw_h, low, high), np.clip(raw_a, low, high)
        lh, la = np.exp(h), np.exp(a)
        loss = lh + la - x * h - y * a + constant
        gh, ga = lh - x, la - y
        gr = 0.0
        if dc:
            rho = p[-1]
            dr = np.select([zero_zero, zero_one, one_zero, one_one], [-lh * la, lh, la, -1])
            t = 1 + rho * dr
            loss -= np.log(t)
            gh -= np.where(zero_zero | zero_one, rho * dr / t, 0)
            ga -= np.where(zero_zero | one_zero, rho * dr / t, 0)
            gr = -float(np.dot(weights, dr / t))
        gh *= weights * ((raw_h > low) & (raw_h < high))
        ga *= weights * ((raw_a > low) & (raw_a < high))
        gat = np.bincount(home, gh, n) + np.bincount(away, ga, n)
        gdf = -np.bincount(away, gh, n) - np.bincount(home, ga, n)
        grad = np.empty_like(p)
        grad[:2] = [(gh + ga).sum(), np.dot(gh, advantage)]
        grad[a_slice] = (gat - gat.mean()) * shrink
        grad[d_slice] = (gdf - gdf.mean()) * shrink
        if dc:
            grad[-1] = gr
        return (float(np.dot(weights, loss) + np.dot(p * penalty, p) / 2), grad + penalty * p)

    size = 2 * n + 2 + int(dc)
    initial = np.zeros(size)
    initial[:2] = [
        math.log(CONFIG["prior_away"]),
        math.log(CONFIG["prior_home"] / CONFIG["prior_away"]),
    ]
    penalty = np.full(size, CONFIG["team_l2"], dtype=float)
    penalty[:2] = CONFIG["league_l2"]
    bounds = [(-1.6, 1.4), (-0.9, 1.2)] + [(-1.8, 1.8)] * (2 * n)
    if dc:
        bounds.append((CONFIG["rho_min"], CONFIG["rho_max"]))
        penalty[-1] = CONFIG["rho_l2"]
    opt = minimize(
        objective,
        initial,
        jac=True,
        method="L-BFGS-B",
        bounds=bounds,
        options={"maxiter": int(CONFIG["max_iterations"])},
    )
    if not opt.success:
        raise InputError(f"{family}_OPTIMIZATION_NOT_CONVERGED")
    if (
        not np.isfinite(opt.x).all()
        or not math.isfinite(opt.fun)
        or any(not lo <= value <= hi for value, (lo, hi) in zip(opt.x, bounds, strict=True))
    ):
        raise InputError(f"{family}_INVALID_PARAMETERS")
    attack, defense = centered(opt.x[a_slice]), centered(opt.x[d_slice])
    return {
        "teams": {name: [float(attack[i]), float(defense[i])] for i, name in enumerate(names)},
        "league": opt.x[:2].tolist(),
        "rho": float(opt.x[-1]) if dc else 0,
        "objective": float(opt.fun),
        "iterations": int(opt.nit),
        "state": "CONVERGED",
        "team_matches": dict(counts),
        "parameter_range": [float(opt.x.min()), float(opt.x.max())],
        "centered_sums": [float(attack.sum()), float(defense.sum())],
    }


def fit_forecast(
    requested: Family,
    data: tuple[Observation, ...],
    home: str,
    away: str,
    neutral: bool | None,
) -> tuple[Fit, ScoreDistribution]:
    reasons: list[str] = []
    counts = Counter(team for m in data for team in (m.home, m.away))
    order: tuple[Family, ...] = ("B2", "B1", "B0")
    for family in order[order.index(requested) :]:
        try:
            if family == "B0":
                first = baseline(requested, data)
                fitted = Fit(requested, family, first.artifact, first.diagnostics, tuple(reasons))
            else:
                if (
                    len(data) < CONFIG["min_matches"]
                    or min(counts[home], counts[away]) < CONFIG["min_team_matches"]
                    or not any(m.goals_home + m.goals_away for m in data)
                ):
                    raise InputError(f"{family}_INSUFFICIENT_INFORMATION")
                artifact = optimize(data, family)
                fitted = Fit(
                    requested,
                    family,
                    artifact,
                    {"training_matches": len(data), "state": artifact["state"]},
                    tuple(reasons),
                )
            distribution = fitted.forecast(home, away, neutral)
            distribution.summary()
            return fitted, distribution
        except (InputError, ArithmeticError, ValueError, RuntimeError) as error:
            if family == "B0":
                raise InputError("B0_UNAVAILABLE") from error
            code = error.code if isinstance(error, InputError) else type(error).__name__
            reasons.append(f"{family}:{code}")
    raise AssertionError("invalid baseline family")
