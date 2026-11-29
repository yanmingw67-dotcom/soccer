"""Content-addressed research artifacts backed by append-only PostgreSQL tables."""

import json
from typing import Any, Literal
from uuid import NAMESPACE_URL, UUID, uuid5

from sqlalchemy import Connection, Engine, text

from backend.app.db.history import one
from backend.app.ingest.contracts import InputError, Namespace, json_hash, json_text

Table = Literal[
    "feature_snapshots",
    "model_versions",
    "predictions",
    "evaluations",
    "backtest_runs",
    "backtest_folds",
    "backtest_items",
    "backtest_results",
]
KEYS: dict[Table, tuple[str, ...]] = {
    "feature_snapshots": ("match_id", "cutoff"),
    "model_versions": ("snapshot_id", "match_id", "cutoff", "family"),
    "predictions": ("model_id", "snapshot_id", "match_id", "cutoff", "family"),
    "evaluations": ("prediction_id", "result_id", "match_id", "family", "as_of"),
    "backtest_runs": ("state",),
    "backtest_folds": ("run_id", "fold_key"),
    "backtest_items": (
        "run_id",
        "fold_key",
        "match_id",
        "policy",
        "family",
        "prediction_id",
        "evaluation_id",
    ),
    "backtest_results": ("run_id",),
}


def read(conn: Connection, table: Table, ns: Namespace, identifier: UUID) -> dict[str, Any]:
    if table not in KEYS:
        raise InputError("ARTIFACT_TABLE_UNKNOWN")
    result = one(
        conn, f"SELECT * FROM fra.{table} WHERE namespace=:ns AND id=:id", ns=ns, id=identifier
    )
    if result is None:
        raise InputError("ARTIFACT_NOT_FOUND")
    checked = address(table, ns, result["content"])
    if checked != (result["sha256"], identifier) or any(
        result["content"]["links"][key] != json.loads(json_text(result[key])) for key in KEYS[table]
    ):
        raise InputError("ARTIFACT_HASH_MISMATCH")
    return dict(result)


def address(table: Table, ns: Namespace, envelope: dict[str, Any]) -> tuple[str, UUID]:
    sha = json_hash(envelope)
    return sha, uuid5(NAMESPACE_URL, f"fra/p2/{ns}/{table}/{sha}")


def _insert(
    conn: Connection, table: Table, ns: Namespace, payload: dict[str, Any], **links: Any
) -> tuple[str, UUID]:
    keys = KEYS[table]
    if set(keys) != set(links):
        raise InputError("ARTIFACT_LINKS_INVALID")
    envelope = {"links": links, "payload": payload}
    sha, identifier = address(table, ns, envelope)
    conn.execute(
        text(f"""
        INSERT INTO fra.{table} (id, namespace, sha256, content, {", ".join(keys)})
        VALUES (:id, :ns, :sha, CAST(:content AS jsonb), {", ".join(":" + k for k in keys)})
        ON CONFLICT DO NOTHING
    """),
        {"id": identifier, "ns": ns, "sha": sha, "content": json_text(envelope), **links},
    )
    return sha, identifier


def write(
    conn: Connection, table: Table, ns: Namespace, payload: dict[str, Any], **links: Any
) -> UUID:
    _, identifier = _insert(conn, table, ns, payload, **links)
    read(conn, table, ns, identifier)
    return identifier


def write_training_snapshot(
    conn: Connection, ns: Namespace, payload: dict[str, Any], **links: Any
) -> UUID:
    """The model login can verify the content address without reading stored inputs."""
    sha, identifier = _insert(conn, "feature_snapshots", ns, payload, **links)
    persisted = one(
        conn,
        "SELECT sha256 FROM fra.feature_snapshots WHERE namespace=:ns AND id=:id",
        ns=ns,
        id=identifier,
    )
    if persisted is None or persisted["sha256"] != sha:
        raise InputError("ARTIFACT_HASH_MISMATCH")
    return identifier


def inspect(engine: Engine, table: Table, ns: Namespace, identifier: UUID) -> dict[str, Any]:
    with engine.connect() as conn:
        return read(conn, table, ns, identifier)
