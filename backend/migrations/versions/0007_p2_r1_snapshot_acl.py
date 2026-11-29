"""Limit prediction workers to content-address checks on stored feature snapshots."""

from alembic import op

revision = "0007_p2_r1_snapshot_acl"
down_revision = "0006_p2_r1_role_boundary"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("REVOKE SELECT ON fra.feature_snapshots FROM fra_model")
    op.execute("GRANT SELECT (id, namespace, sha256) ON fra.feature_snapshots TO fra_model")


def downgrade() -> None:
    op.execute("REVOKE SELECT (id, namespace, sha256) ON fra.feature_snapshots FROM fra_model")
    op.execute("GRANT SELECT ON fra.feature_snapshots TO fra_model")
