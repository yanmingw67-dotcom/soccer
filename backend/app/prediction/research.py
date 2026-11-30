"""Train and freeze predictions without access to evaluation labels."""

import json
from dataclasses import asdict
from importlib.metadata import version
from platform import machine, python_version
from time import perf_counter
from typing import Any

from sqlalchemy import Engine

from backend.app.db.history import one
from backend.app.features.training import TrainingSnapshot
from backend.app.ingest.contracts import InputError, json_hash, json_text
from backend.app.modeling.baselines import CONFIG, VERSION, Family, fit_forecast
from backend.app.registry.research import address, write, write_training_snapshot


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
    if target.mode == "LIVE":
        sha, proof_id = address(
            "feature_snapshots", ns,
            {"links": {"match_id": match, "cutoff": cutoff}, "payload": content},
        )
        with worker.connect() as conn:
            admission = one(conn, """
                SELECT snapshot_id FROM fra.p3_proofs
                WHERE snapshot_id=:id AND namespace=:ns AND match_id=:match
                  AND cutoff=:cutoff AND kickoff=:kickoff AND sha256=:sha
                  AND mode='LIVE' AND policy=:policy AND admission_version='p3-pit-v1'
                  AND issuer='fra_p3_trusted' AND deadline > clock_timestamp()
            """, id=proof_id, ns=ns, match=match, cutoff=cutoff,
                kickoff=target.schedule.kickoff_utc, sha=sha, policy=target.policy)
        if admission is None:
            raise InputError("P3_SNAPSHOT_UNAUTHORIZED")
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
        if target.mode == "LIVE" and one(conn, """
            SELECT snapshot_id FROM fra.p3_proofs
            WHERE snapshot_id=:id AND deadline > clock_timestamp()
        """, id=feature) is None:
            raise InputError("P3_SNAPSHOT_EXPIRED")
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
