"""Load regulation labels only after the prediction exists and freeze the scoring revision."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import Connection, Engine

from backend.app.db.history import rows
from backend.app.evaluation.frozen import frozen_contract, score_frozen
from backend.app.ingest.contracts import InputError, Namespace, json_hash, utc
from backend.app.registry.research import read, write

SCORING_VERSION = "p2-score-frozen-v1"


def evaluate(
    engine: Engine,
    ns: Namespace,
    prediction_id: UUID,
    as_of: datetime,
    code_commit: str,
) -> dict[str, Any]:
    with engine.begin() as conn:
        prediction = read(conn, "predictions", ns, prediction_id)
        return evaluate_frozen(conn, ns, prediction, as_of, code_commit)


def evaluate_frozen(
    conn: Connection,
    ns: Namespace,
    prediction: dict[str, Any],
    as_of: datetime,
    code_commit: str,
) -> dict[str, Any]:
    stored_prediction = read(conn, "predictions", ns, UUID(str(prediction["id"])))
    if stored_prediction != prediction:
        raise InputError("EVALUATION_PREDICTION_NOT_AUTHORITATIVE")
    model = read(conn, "model_versions", ns, stored_prediction["model_id"])
    keys = ("match_id", "snapshot_id", "family", "cutoff")
    if any(model[key] != stored_prediction[key] for key in keys):
        raise InputError("EVALUATION_MODEL_LINK_MISMATCH")
    distribution = stored_prediction["content"]["payload"]["distribution"]
    if model["content"]["payload"]["effective_family"] != distribution["effective_family"]:
        raise InputError("EVALUATION_MODEL_LINK_MISMATCH")
    as_of = utc(as_of)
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
    metrics, category = score_frozen(payload, label["goals_home"], label["goals_away"])
    record = {
        "metrics": metrics,
        "scoring_version": SCORING_VERSION,
        "distribution_sha256": payload["distribution_sha256"],
        "distribution_contract": frozen_contract(payload),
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
        prediction_id=prediction["id"],
        match_id=prediction["match_id"],
        result_id=label["id"],
        as_of=as_of,
        family=prediction["family"],
    )
    return dict(record, evaluation_id=str(identifier), result_id=str(label["id"]))
