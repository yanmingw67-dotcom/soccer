"""Load regulation labels only after the prediction exists and freeze the scoring revision."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Engine

from backend.app.db.history import rows
from backend.app.ingest.contracts import InputError, Namespace, json_hash, utc
from backend.app.modeling.distribution import ScoreDistribution
from backend.app.registry.research import read, write

SCORING_VERSION = "p2-score-v1"


def evaluate(
    engine: Engine,
    ns: Namespace,
    prediction_id: UUID,
    as_of: datetime,
    code_commit: str,
) -> dict[str, Any]:
    as_of = utc(as_of)
    with engine.begin() as conn:
        prediction = read(conn, "predictions", ns, prediction_id)
        if as_of < prediction["cutoff"]:
            raise InputError("EVALUATION_AS_OF_BEFORE_CUTOFF")
        labels = rows(
            conn,
            """
            SELECT id, revision, status, goals_home, goals_away, raw_id, observed_at
            FROM fra.match_results
            WHERE namespace=:ns AND match_id=:match AND observed_at<=:as_of
            ORDER BY revision DESC LIMIT 1
        """,
            ns=ns,
            match=prediction["match_id"],
            as_of=as_of,
        )
        if not labels:
            raise InputError("EVALUATION_LABEL_NOT_OBSERVED")
        label = labels[0]
        if label["status"] != "FINISHED":
            raise InputError(f"EVALUATION_STATUS_{label['status']}")
        payload = prediction["content"]["payload"]
        stored = payload["distribution"]
        if json_hash(stored) != payload["distribution_sha256"]:
            raise InputError("EVALUATION_DISTRIBUTION_HASH_MISMATCH")
        distribution = ScoreDistribution.build(
            stored["requested_family"],
            stored["effective_family"],
            stored["parameter_version"],
            stored["home_rate"],
            stored["away_rate"],
            stored["rho"],
        )
        metrics = distribution.score(label["goals_home"], label["goals_away"])
        category = (
            0
            if label["goals_home"] > label["goals_away"]
            else int(label["goals_home"] < label["goals_away"]) + 1
        )
        record = {
            "metrics": metrics,
            "scoring_version": SCORING_VERSION,
            "code_commit": code_commit,
            "label_revision": label["revision"],
            "raw_id": label["raw_id"],
            "actual_wdl": category,
        }
        identifier = write(
            conn,
            "evaluations",
            ns,
            record,
            prediction_id=prediction_id,
            match_id=prediction["match_id"],
            result_id=label["id"],
            as_of=as_of,
            family=prediction["family"],
        )
    return dict(record, evaluation_id=str(identifier), result_id=str(label["id"]))
