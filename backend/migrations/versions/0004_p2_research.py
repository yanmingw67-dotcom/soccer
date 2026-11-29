"""Append-only research artifacts and namespace-scoped references."""

from alembic import op

revision = "0004_p2_research"
down_revision = "0003_p1_evidence"
branch_labels = None
depends_on = None

TABLES = {
    "feature_snapshots": """
        match_id uuid NOT NULL, cutoff timestamptz NOT NULL,
        UNIQUE(namespace, id, match_id, cutoff),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id)
    """,
    "model_versions": """
        snapshot_id uuid NOT NULL, match_id uuid NOT NULL, cutoff timestamptz NOT NULL,
        family text NOT NULL CHECK (family IN ('B0','B1','B2')),
        UNIQUE(namespace,id,snapshot_id,match_id,cutoff,family),
        FOREIGN KEY (namespace,snapshot_id,match_id,cutoff)
            REFERENCES fra.feature_snapshots(namespace,id,match_id,cutoff)
    """,
    "predictions": """
        model_id uuid NOT NULL, snapshot_id uuid NOT NULL, match_id uuid NOT NULL,
        cutoff timestamptz NOT NULL, family text NOT NULL,
        UNIQUE(namespace,id,match_id,family),
        UNIQUE(namespace,model_id,snapshot_id,match_id,cutoff),
        FOREIGN KEY (namespace,model_id,snapshot_id,match_id,cutoff,family)
            REFERENCES fra.model_versions(namespace,id,snapshot_id,match_id,cutoff,family)
    """,
    "evaluations": """
        prediction_id uuid NOT NULL, result_id uuid NOT NULL, match_id uuid NOT NULL,
        family text NOT NULL, as_of timestamptz NOT NULL,
        UNIQUE(namespace,id,prediction_id,match_id,family),
        FOREIGN KEY (namespace,prediction_id,match_id,family)
            REFERENCES fra.predictions(namespace,id,match_id,family),
        FOREIGN KEY (namespace,match_id,result_id)
            REFERENCES fra.match_results(namespace,match_id,id)
    """,
    "backtest_runs": "state text NOT NULL CHECK (state = 'FROZEN')",
    "backtest_folds": """
        run_id uuid NOT NULL, fold_key text NOT NULL,
        UNIQUE(namespace,run_id,fold_key),
        FOREIGN KEY (namespace,run_id) REFERENCES fra.backtest_runs(namespace,id)
    """,
    "backtest_items": """
        run_id uuid NOT NULL, fold_key text NOT NULL, match_id uuid NOT NULL,
        policy text NOT NULL, family text NOT NULL CHECK (family IN ('B0','B1','B2')),
        prediction_id uuid, evaluation_id uuid,
        UNIQUE(namespace,run_id,fold_key,match_id,policy,family),
        CHECK (evaluation_id IS NULL OR prediction_id IS NOT NULL),
        FOREIGN KEY (namespace,run_id,fold_key)
            REFERENCES fra.backtest_folds(namespace,run_id,fold_key),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id),
        FOREIGN KEY (namespace,prediction_id,match_id,family)
            REFERENCES fra.predictions(namespace,id,match_id,family),
        FOREIGN KEY (namespace,evaluation_id,prediction_id,match_id,family)
            REFERENCES fra.evaluations(namespace,id,prediction_id,match_id,family)
    """,
    "backtest_results": """
        run_id uuid NOT NULL, UNIQUE(namespace,run_id),
        FOREIGN KEY (namespace,run_id) REFERENCES fra.backtest_runs(namespace,id)
    """,
}


def upgrade() -> None:
    op.execute("""
        CREATE TABLE fra.p2_evidence_revocations (
            namespace text NOT NULL CHECK (namespace IN ('REAL','TEST','SIMULATED')),
            revision_id uuid NOT NULL, reason text NOT NULL CHECK (length(reason) > 0),
            created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
            PRIMARY KEY (namespace, revision_id)
        )
    """)
    op.execute("ALTER TABLE fra.p2_evidence_revocations ENABLE ROW LEVEL SECURITY")
    op.execute("""
        CREATE POLICY real_read ON fra.p2_evidence_revocations FOR SELECT TO fra_api
        USING (namespace = 'REAL')
    """)
    op.execute("GRANT SELECT ON fra.p2_evidence_revocations TO fra_api")
    op.execute("""
        CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE
        ON fra.p2_evidence_revocations FOR EACH STATEMENT EXECUTE FUNCTION fra.p1_reject_mutation()
    """)
    for table, schema in TABLES.items():
        op.execute(f"""
            CREATE TABLE fra.{table} (
                id uuid PRIMARY KEY,
                namespace text NOT NULL CHECK (namespace IN ('REAL','TEST','SIMULATED')),
                content jsonb NOT NULL CHECK (jsonb_typeof(content) = 'object'),
                sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{{64}}$'),
                created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
                UNIQUE(namespace,id), UNIQUE(namespace,sha256),
                {schema}
            )
        """)
        op.execute(f"ALTER TABLE fra.{table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON fra.{table}
            FOR EACH STATEMENT EXECUTE FUNCTION fra.p1_reject_mutation()
        """)
        op.execute(f"GRANT SELECT ON fra.{table} TO fra_api")
        op.execute(f"""
            CREATE POLICY real_read ON fra.{table} FOR SELECT TO fra_api
            USING (namespace = 'REAL')
        """)
        owner = "fra_eval" if table == "evaluations" else "fra_model"
        op.execute(f"GRANT SELECT ON fra.{table} TO fra_model, fra_eval, fra_modeltest")
        op.execute(f"GRANT INSERT ON fra.{table} TO {owner}, fra_modeltest")
        op.execute(f"""
            CREATE POLICY research_read ON fra.{table} FOR SELECT TO fra_model, fra_eval
            USING (namespace = 'REAL')
        """)
        op.execute(f"""
            CREATE POLICY research_insert ON fra.{table} FOR INSERT TO {owner}
            WITH CHECK (namespace = 'REAL')
        """)
        op.execute(f"""
            CREATE POLICY test_rw ON fra.{table} TO fra_modeltest
            USING (namespace = 'TEST') WITH CHECK (namespace = 'TEST')
        """)

    op.execute("CREATE INDEX prediction_target ON fra.predictions(namespace,match_id,cutoff)")
    op.execute("CREATE INDEX evaluation_prediction ON fra.evaluations(namespace,prediction_id)")
    op.execute("GRANT SELECT ON fra.match_results, fra.matches TO fra_eval")
    for table in ("match_results", "matches"):
        op.execute(f"""
            CREATE POLICY p2_eval_real ON fra.{table} FOR SELECT TO fra_eval
            USING (namespace = 'REAL')
        """)


def downgrade() -> None:
    op.execute("DROP TABLE fra.p2_evidence_revocations")
    for table in ("match_results", "matches"):
        op.execute(f"DROP POLICY p2_eval_real ON fra.{table}")
        op.execute(f"REVOKE SELECT ON fra.{table} FROM fra_eval")
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE fra.{table}")
