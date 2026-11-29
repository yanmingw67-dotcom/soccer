"""Train and freeze predictions without access to evaluation labels."""

import json
from dataclasses import asdict
from importlib.metadata import version
from platform import machine, python_version
from time import perf_counter
from typing import Any

from sqlalchemy import Engine

from backend.app.features.training import TrainingSnapshot
from backend.app.ingest.contracts import json_hash, json_text
from backend.app.modeling.baselines import CONFIG, VERSION, Family, fit_forecast
from backend.app.registry.research import write, write_training_snapshot


def environment() -> dict[str, str]:
    return {
        "python": python_version(),
        "machine": machine(),
        **{name: version(name) for name in ("numpy", "scipy", "psycopg", "sqlalchemy")},
    }


def predict(
    worker: Engine,
    snapshot: TrainingSnapshot,
    family: Family,
    code_commit: str,
    seed: int,
    *,
    train_only: bool = False,
) -> dict[str, Any]:
    content = snapshot.content
    data = snapshot.observations()
    target = snapshot.envelope.features.target
    cutoff = target.cutoff
    ns = target.namespace
    match = target.match_id
    start = perf_counter()
    fitted, dist = fit_forecast(
        family, data, str(target.home_id), str(target.away_id), target.schedule.neutral
    )
    elapsed = perf_counter() - start
    dates = [row.local_date for row in snapshot.envelope.features.observations]
    training_range = [min(dates), max(dates)] if dates else []
    counts = [
        sum(team in (obs.home, obs.away) for obs in data)
        for team in (str(target.home_id), str(target.away_id))
    ]
    probabilities = {
        **asdict(dist),
        "derived": dist.summary(),
        "tail_rule": "rectangular overflow by independent marginal survival; DC entirely in grid",
        "logpmf_rule": "analytic log PMF and tau; numerical underflow fails explicitly",
    }
    with worker.begin() as conn:
        links = {"match_id": match, "cutoff": cutoff}
        feature = write_training_snapshot(conn, ns, content, **links)
        model = write(
            conn,
            "model_versions",
            ns,
            {
                "family": family,
                "effective_family": fitted.effective,
                "schema_version": 1,
                "configuration": CONFIG,
                "parameter_version": VERSION,
                "research_state": "RESEARCH",
                "training_window": training_range,
                "input_sha256": snapshot.feature_sha256,
                "snapshot_payload_sha256": snapshot.sha256,
                "code_commit": code_commit,
                "environment": environment(),
                "seed": seed,
                "parameters": fitted.artifact,
                "parameters_sha256": json_hash(fitted.artifact),
                "diagnostics": fitted.diagnostics,
                "fallback": fitted.fallback,
                "target_team_training_counts": counts,
                "cold_start": min(counts) < 4,
            },
            snapshot_id=feature,
            family=family,
            **links,
        )
        prediction = (
            None
            if train_only
            else write(
                conn,
                "predictions",
                ns,
                {
                    "state": "FROZEN",
                    "distribution": probabilities,
                    "distribution_contract": "p2-joint-poisson-dc-v1",
                    "fallback": fitted.fallback,
                    "distribution_sha256": json_hash(probabilities),
                },
                model_id=model,
                snapshot_id=feature,
                family=family,
                **links,
            )
        )
    # Normalize representations to the same wire format used on inspection.
    return dict(
        json.loads(
            json_text(
                {
                    "prediction_id": prediction,
                    "input_sha256": snapshot.feature_sha256,
                    "snapshot_payload_sha256": snapshot.sha256,
                    "model_id": model,
                    "snapshot_id": feature,
                    "effective_family": fitted.effective,
                    "parameters_sha256": json_hash(fitted.artifact),
                    "distribution_sha256": json_hash(probabilities),
                    "fallback": fitted.fallback,
                    "elapsed_seconds": elapsed,
                    "cold_start": min(counts) < 4,
                    "observations": len(data),
                    "team_counts": counts,
                    "probabilities": probabilities,
                }
            )
        )
    )
