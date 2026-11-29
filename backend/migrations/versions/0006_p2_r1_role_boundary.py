"""Keep evaluation and legacy label-bearing snapshots outside the model role."""

from alembic import op

revision = "0006_p2_r1_role_boundary"
down_revision = "0005_p2_test_roles"
branch_labels = None
depends_on = None

RUN_TABLES = ("backtest_runs", "backtest_folds", "backtest_items", "backtest_results")
READ_PROTECTED = ("evaluations", *RUN_TABLES)


def upgrade() -> None:
    for table in READ_PROTECTED:
        op.execute(f"REVOKE SELECT ON fra.{table} FROM fra_model")
        op.execute(f"ALTER POLICY research_read ON fra.{table} TO fra_eval")
    for table in RUN_TABLES:
        op.execute(f"REVOKE INSERT ON fra.{table} FROM fra_model")
        op.execute(f"GRANT INSERT ON fra.{table} TO fra_eval")
        op.execute(f"ALTER POLICY research_insert ON fra.{table} TO fra_eval")
    op.execute("ALTER POLICY research_read ON fra.feature_snapshots TO fra_eval")
    op.execute("""
        CREATE POLICY safe_model_snapshot ON fra.feature_snapshots FOR SELECT TO fra_model
        USING (namespace = 'REAL' AND content#>>'{payload,schema_version}' = '2')
    """)
    op.execute("""
        ALTER POLICY research_insert ON fra.feature_snapshots
        WITH CHECK (namespace = 'REAL' AND content#>>'{payload,schema_version}' = '2')
    """)


def downgrade() -> None:
    op.execute("""
        ALTER POLICY research_insert ON fra.feature_snapshots WITH CHECK (namespace = 'REAL')
    """)
    op.execute("DROP POLICY safe_model_snapshot ON fra.feature_snapshots")
    op.execute("ALTER POLICY research_read ON fra.feature_snapshots TO fra_model, fra_eval")
    for table in RUN_TABLES:
        op.execute(f"ALTER POLICY research_insert ON fra.{table} TO fra_model")
        op.execute(f"REVOKE INSERT ON fra.{table} FROM fra_eval")
        op.execute(f"GRANT INSERT ON fra.{table} TO fra_model")
    for table in READ_PROTECTED:
        op.execute(f"ALTER POLICY research_read ON fra.{table} TO fra_model, fra_eval")
        op.execute(f"GRANT SELECT ON fra.{table} TO fra_model")
