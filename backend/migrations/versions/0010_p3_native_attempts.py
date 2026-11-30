"""Capture native supplier quota and audit evidence."""

from alembic import op

revision = "0010_p3_native_attempts"
down_revision = "0009_p3_r1_sources"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        ALTER TABLE fra.p3_source_attempts
            ADD COLUMN native_provider text,
            ADD COLUMN native_resource text,
            ADD COLUMN native_sha256 text,
            ADD COLUMN native_issues jsonb;
        ALTER TABLE fra.p3_source_attempts
            ADD FOREIGN KEY(namespace,source,native_sha256)
            REFERENCES fra.p3_raw(namespace,source,sha256);
        CREATE INDEX p3_native_provider_quota ON fra.p3_source_attempts
            (native_provider,started_at DESC) WHERE native_provider IS NOT NULL;
    """)


def downgrade() -> None:
    op.execute("""
        DROP INDEX fra.p3_native_provider_quota;
        ALTER TABLE fra.p3_source_attempts DROP COLUMN native_provider,
            DROP COLUMN native_resource,DROP COLUMN native_sha256,DROP COLUMN native_issues;
    """)
