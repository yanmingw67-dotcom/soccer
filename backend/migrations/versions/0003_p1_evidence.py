"""Add append-only historical evidence anchored to original P1 revisions."""

from alembic import op

revision = "0003_p1_evidence"
down_revision = "0002_p1_history"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for table in ("match_results", "match_revisions"):
        op.execute(f"ALTER TABLE fra.{table} ADD UNIQUE (namespace,match_id,id)")
    op.execute("""
        CREATE TABLE fra.historical_evidence (
            id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            namespace text NOT NULL,
            match_id uuid NOT NULL,
            result_id uuid NOT NULL,
            schedule_id uuid,
            source_id uuid NOT NULL,
            kind text NOT NULL CHECK (kind IN ('D_PLUS_2','STRICT_RESULT','SCHEDULE','EXCLUSION')),
            available_at timestamptz,
            observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            payload jsonb NOT NULL,
            payload_sha256 text NOT NULL CHECK (payload_sha256 ~ '^[0-9a-f]{64}$'),
            UNIQUE (namespace,match_id,payload_sha256),
            FOREIGN KEY (namespace,match_id,result_id)
                REFERENCES fra.match_results(namespace,match_id,id),
            FOREIGN KEY (namespace,match_id,schedule_id)
                REFERENCES fra.match_revisions(namespace,match_id,id),
            FOREIGN KEY (namespace,source_id) REFERENCES fra.data_sources(namespace,id),
            CHECK ((kind='SCHEDULE') = (schedule_id IS NOT NULL)),
            CHECK ((kind='EXCLUSION') = (available_at IS NULL)),
            CHECK (available_at <= observed_at)
        )
    """)
    op.execute("""
        CREATE INDEX historical_evidence_lookup
        ON fra.historical_evidence(namespace,match_id,kind,available_at)
    """)
    op.execute("ALTER TABLE fra.historical_evidence ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY importer ON fra.historical_evidence TO fra_import
        USING (true) WITH CHECK (true)
    """)
    op.execute("""
        CREATE POLICY real_read ON fra.historical_evidence FOR SELECT TO fra_api
        USING (namespace = 'REAL')
    """)
    op.execute("GRANT SELECT ON fra.historical_evidence TO fra_import, fra_api")
    op.execute("""
        GRANT INSERT (namespace,match_id,result_id,schedule_id,source_id,kind,
                      available_at,payload,payload_sha256)
        ON fra.historical_evidence TO fra_import
    """)
    op.execute("""
        CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON fra.historical_evidence
        FOR EACH ROW EXECUTE FUNCTION fra.p1_reject_mutation()
    """)


def downgrade() -> None:
    op.execute("DROP TABLE fra.historical_evidence")
    for table in ("match_results", "match_revisions"):
        op.execute(f"ALTER TABLE fra.{table} DROP CONSTRAINT {table}_namespace_match_id_id_key")
