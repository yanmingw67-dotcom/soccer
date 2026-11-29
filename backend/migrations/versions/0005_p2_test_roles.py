"""Permit isolated TEST replay without granting evaluation labels to the REAL model worker."""

from alembic import op

revision = "0005_p2_test_roles"
down_revision = "0004_p2_research"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("GRANT SELECT ON fra.p2_evidence_revocations TO fra_import")
    op.execute("""
        CREATE POLICY p2_import_test ON fra.p2_evidence_revocations FOR SELECT TO fra_import
        USING (namespace = 'TEST')
    """)
    op.execute("GRANT SELECT ON fra.match_results TO fra_modeltest")
    op.execute("""
        CREATE POLICY p2_eval_test ON fra.match_results FOR SELECT TO fra_modeltest
        USING (namespace = 'TEST')
    """)


def downgrade() -> None:
    op.execute("DROP POLICY p2_eval_test ON fra.match_results")
    op.execute("REVOKE SELECT ON fra.match_results FROM fra_modeltest")
    op.execute("DROP POLICY p2_import_test ON fra.p2_evidence_revocations")
    op.execute("REVOKE SELECT ON fra.p2_evidence_revocations FROM fra_import")
