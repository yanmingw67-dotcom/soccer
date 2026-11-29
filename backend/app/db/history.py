from typing import Any
from uuid import UUID

from sqlalchemy import Connection, text
from sqlalchemy.engine import RowMapping

from backend.app.ingest.contracts import json_text

SCHEMA_HEAD = "0006_p2_r1_role_boundary"
API_READINESS = """
    SELECT
        (SELECT array_agg(version_num) FROM fra.alembic_version) = ARRAY[:head]::varchar[]
        AND has_schema_privilege(current_user, 'fra', 'USAGE')
        AND has_table_privilege(current_user, 'fra.data_sources', 'SELECT')
        AND has_table_privilege(current_user, 'fra.quality_reports', 'SELECT')
        AND has_table_privilege(current_user, 'fra.import_batches', 'SELECT')
        AND has_table_privilege(current_user, 'fra.matches', 'SELECT')
        AND has_table_privilege(current_user, 'fra.competitions', 'SELECT')
        AND has_table_privilege(current_user, 'fra.seasons', 'SELECT')
        AND has_table_privilege(current_user, 'fra.teams', 'SELECT')
        AND has_table_privilege(current_user, 'fra.match_revisions', 'SELECT')
        AND has_table_privilege(current_user, 'fra.match_results', 'SELECT')
        AND has_table_privilege(current_user, 'fra.historical_evidence', 'SELECT')
        AND has_table_privilege(current_user, 'fra.match_source_links', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_artifacts', 'sha256', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_artifacts', 'source_id', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_artifacts', 'byte_size', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_artifacts', 'id', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_artifacts', 'namespace', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_records', 'line_number', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_records', 'line_hash', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_records', 'batch_id', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_records', 'id', 'SELECT')
        AND has_column_privilege(current_user, 'fra.raw_records', 'namespace', 'SELECT')
"""


def one(conn: Connection, query: str, **params: Any) -> RowMapping | None:
    return conn.execute(text(query), params).mappings().one_or_none()


def rows(conn: Connection, query: str, **params: Any) -> list[RowMapping]:
    return list(conn.execute(text(query), params).mappings())


def insert(
    conn: Connection,
    table: str,
    values: dict[str, Any],
    *,
    json_fields: tuple[str, ...] = (),
    ignore_conflict: bool = False,
) -> UUID | None:
    # Table and column names are supplied only by the repository code.
    columns = ",".join(values)
    expressions = ",".join(
        f"CAST(:{key} AS jsonb)" if key in json_fields else f":{key}" for key in values
    )
    params = {
        key: json_text(value) if key in json_fields else value for key, value in values.items()
    }
    conflict = "ON CONFLICT DO NOTHING" if ignore_conflict else ""
    result = conn.execute(
        text(f"INSERT INTO fra.{table} ({columns}) VALUES ({expressions}) {conflict} RETURNING id"),
        params,
    ).scalar_one_or_none()
    return UUID(str(result)) if result else None
