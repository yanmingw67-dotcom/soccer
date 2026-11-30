"""Source health, point-in-time receipt membership and live acquisition audit."""

from alembic import op

revision = "0009_p3_r1_sources"
down_revision = "0008_p3_workbench"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE fra.p3_jobs ADD COLUMN source text;
        ALTER TABLE fra.p3_sources
            ADD COLUMN freshness_seconds integer NOT NULL DEFAULT 900 CHECK (freshness_seconds>0),
            ADD COLUMN last_failure timestamptz,
            ADD COLUMN last_error text;
        CREATE TABLE fra.p3_source_receipts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            namespace text NOT NULL,
            source text NOT NULL,
            observed_at timestamptz NOT NULL,
            source_as_of timestamptz CHECK(source_as_of<=observed_at),
            mode text NOT NULL CHECK(mode IN ('FULL','DELTA')),
            sha256 text NOT NULL,
            event_keys jsonb NOT NULL CHECK(jsonb_typeof(event_keys)='array'),
            FOREIGN KEY(namespace,source) REFERENCES fra.p3_sources(namespace,source)
        );
        CREATE INDEX p3_source_receipts_scope ON fra.p3_source_receipts
           (namespace,source,observed_at DESC);
        CREATE TABLE fra.p3_source_attempts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            namespace text NOT NULL,
            source text NOT NULL,
            started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            finished_at timestamptz,
            error_code text,
            FOREIGN KEY(namespace,source) REFERENCES fra.p3_sources(namespace,source)
        );
        CREATE INDEX p3_source_attempts_scope ON fra.p3_source_attempts
           (namespace,source,started_at DESC);
        CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE
        ON fra.p3_source_receipts FOR EACH STATEMENT EXECUTE FUNCTION fra.p1_reject_mutation();
        GRANT SELECT ON fra.p3_source_receipts,fra.p3_source_attempts TO fra_api;
        DO $$ BEGIN
          IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fra_p3_trusted') THEN
            GRANT INSERT ON fra.p3_source_receipts TO fra_p3_trusted;
            GRANT INSERT,UPDATE ON fra.p3_source_attempts TO fra_p3_trusted;
          END IF;
        END $$;
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE fra.p3_jobs DROP COLUMN source;
        DROP TABLE fra.p3_source_attempts,fra.p3_source_receipts;
        ALTER TABLE fra.p3_sources DROP COLUMN freshness_seconds,
            DROP COLUMN last_failure,DROP COLUMN last_error;
    """)
