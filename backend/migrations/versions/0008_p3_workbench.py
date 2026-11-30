"""P3 source ledger, admission, durable research queue and reports."""

from alembic import op

revision = "0008_p3_workbench"
down_revision = "0007_p2_r1_snapshot_acl"
branch_labels = None
depends_on = None

SCHEMA = """
CREATE TABLE fra.p3_sources (
    namespace text NOT NULL CHECK(namespace IN ('REAL','TEST','SIMULATED')),
    source text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('LOTTERY','FIXTURE')),
    permission_ref text NOT NULL,
    llm_allowed boolean NOT NULL DEFAULT false,
    enabled boolean NOT NULL DEFAULT false,
    connected boolean NOT NULL DEFAULT false,
    last_seen timestamptz,
    PRIMARY KEY(namespace,source)
);
CREATE TABLE fra.p3_raw (
    namespace text NOT NULL,
    source text NOT NULL,
    sha256 text NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    body bytea NOT NULL,
    PRIMARY KEY(namespace,source,sha256),
    FOREIGN KEY(namespace,source) REFERENCES fra.p3_sources(namespace,source)
);
CREATE TABLE fra.p3_observations (
    id uuid PRIMARY KEY,
    namespace text NOT NULL,
    source text NOT NULL,
    raw_sha256 text NOT NULL,
    external_key text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('LOTTERY','FIXTURE','FACTOR','MARKET','SETTLEMENT','RESULT')),
    match_id uuid,
    observed_at timestamptz NOT NULL,
    available_at timestamptz NOT NULL,
    sha256 text NOT NULL,
    body jsonb NOT NULL,
    CHECK (observed_at <= available_at),
    FOREIGN KEY(namespace,source,raw_sha256) REFERENCES fra.p3_raw(namespace,source,sha256),
    FOREIGN KEY(namespace,match_id) REFERENCES fra.matches(namespace,id)
);
CREATE INDEX p3_observation_match ON fra.p3_observations(namespace,match_id,observed_at);
CREATE INDEX p3_observation_key ON fra.p3_observations
    (namespace,kind,source,external_key,observed_at DESC);
CREATE TABLE fra.p3_links (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    namespace text NOT NULL,
    source text NOT NULL,
    external_key text NOT NULL,
    match_id uuid,
    state text NOT NULL CHECK(state IN ('MATCHED','UNMATCHED','AMBIGUOUS','REVOKED')),
    actor text NOT NULL,
    reason text NOT NULL,
    candidates jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((state='MATCHED')=(match_id IS NOT NULL)),
    FOREIGN KEY(namespace,source) REFERENCES fra.p3_sources(namespace,source),
    FOREIGN KEY(namespace,match_id) REFERENCES fra.matches(namespace,id)
);
CREATE INDEX p3_link_identity ON fra.p3_links(namespace,source,external_key,id DESC);
CREATE TABLE fra.p3_jobs (
    id uuid PRIMARY KEY,
    namespace text NOT NULL CHECK(namespace IN ('REAL','TEST','SIMULATED')),
    idem_key text NOT NULL,
    request_hash text NOT NULL,
    kind text NOT NULL CHECK(kind IN ('MATCH_RESEARCH','BATCH_RESEARCH','SOURCE_REFRESH')),
    state text NOT NULL CHECK(state IN
        ('QUEUED','RUNNING','SUCCEEDED','PARTIAL','FAILED','BLOCKED','CANCELLED','EXPIRED')),
    ai boolean NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(namespace,idem_key)
);
CREATE TABLE fra.p3_items (
    id uuid PRIMARY KEY,
    job_id uuid NOT NULL REFERENCES fra.p3_jobs(id),
    match_id uuid,
    state text NOT NULL CHECK(state IN
        ('QUEUED','RUNNING','READY','AGENT','ANALYZED',
         'SUCCEEDED','PARTIAL','FAILED','BLOCKED','CANCELLED','EXPIRED')),
    cutoff timestamptz,
    deadline timestamptz,
    kickoff timestamptz,
    attempt integer NOT NULL DEFAULT 0,
    lease_until timestamptz,
    error_code text,
    snapshot_id uuid,
    statistics jsonb,
    updated_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE NULLS NOT DISTINCT(job_id,match_id)
);
CREATE INDEX p3_item_queue ON fra.p3_items(state,updated_at);
CREATE TABLE fra.p3_job_events (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    item_id uuid NOT NULL REFERENCES fra.p3_items(id),
    attempt integer NOT NULL,
    state text NOT NULL,
    error_code text,
    at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE fra.p3_proofs (
    snapshot_id uuid PRIMARY KEY REFERENCES fra.feature_snapshots(id),
    namespace text NOT NULL,
    match_id uuid NOT NULL,
    cutoff timestamptz NOT NULL,
    kickoff timestamptz NOT NULL,
    deadline timestamptz NOT NULL,
    sha256 text NOT NULL,
    mode text NOT NULL CHECK(mode='LIVE'),
    policy text NOT NULL CHECK(policy='p1-strict-v1'),
    admission_version text NOT NULL CHECK(admission_version='p3-pit-v1'),
    issuer text NOT NULL DEFAULT session_user,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK(cutoff<=created_at AND created_at<deadline AND deadline<kickoff),
    FOREIGN KEY(namespace,snapshot_id,match_id,cutoff)
        REFERENCES fra.feature_snapshots(namespace,id,match_id,cutoff)
);
CREATE TABLE fra.p3_agent_inputs (
    item_id uuid PRIMARY KEY REFERENCES fra.p3_items(id),
    namespace text NOT NULL,
    deadline timestamptz NOT NULL,
    body jsonb NOT NULL
);
CREATE TABLE fra.p3_checkpoints (
    item_id uuid NOT NULL REFERENCES fra.p3_items(id),
    attempt integer NOT NULL,
    node text NOT NULL,
    body jsonb NOT NULL,
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY(item_id,attempt,node)
);
CREATE TABLE fra.p3_attempts (
    id uuid PRIMARY KEY,
    item_id uuid NOT NULL REFERENCES fra.p3_items(id),
    attempt integer NOT NULL,
    node text NOT NULL,
    call_no integer NOT NULL,
    provider text NOT NULL,
    model text NOT NULL,
    reserved_tokens integer NOT NULL,
    reserved_cost_micros bigint NOT NULL,
    input_tokens integer,
    output_tokens integer,
    elapsed_ms integer,
    outcome text NOT NULL DEFAULT 'USAGE_UNKNOWN',
    at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(item_id,node,call_no)
);
CREATE TABLE fra.p3_reports (
    item_id uuid PRIMARY KEY REFERENCES fra.p3_items(id),
    namespace text NOT NULL,
    match_id uuid NOT NULL,
    cutoff timestamptz NOT NULL,
    snapshot_id uuid NOT NULL REFERENCES fra.p3_proofs(snapshot_id),
    body jsonb NOT NULL,
    sha256 text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY(namespace,match_id) REFERENCES fra.matches(namespace,id)
);
"""

IMMUTABLE = (
    "raw", "observations", "links", "proofs", "agent_inputs", "checkpoints", "reports", "job_events"
)


def upgrade() -> None:
    op.execute(SCHEMA)
    for table in ("match_revisions", "competitions", "seasons"):
        op.execute(f"GRANT SELECT ON fra.{table} TO fra_eval")
        op.execute(f"""
            CREATE POLICY p3_eval_cohort ON fra.{table} FOR SELECT TO fra_eval
            USING (namespace='REAL')
        """)
    for table in IMMUTABLE:
        op.execute(f"""
            CREATE TRIGGER immutable BEFORE UPDATE OR DELETE OR TRUNCATE ON fra.p3_{table}
            FOR EACH STATEMENT EXECUTE FUNCTION fra.p1_reject_mutation()
        """)
    op.execute("""

        GRANT SELECT,INSERT,UPDATE ON fra.p3_jobs,fra.p3_items TO fra_api;
        ALTER TABLE fra.p3_observations ENABLE ROW LEVEL SECURITY;
        CREATE POLICY api_lottery_observations ON fra.p3_observations FOR SELECT TO fra_api
            USING (kind='LOTTERY');
        GRANT SELECT ON fra.p3_sources,fra.p3_observations,
            fra.p3_proofs,fra.p3_agent_inputs,fra.p3_reports TO fra_api;
        GRANT SELECT (namespace,source,sha256,observed_at) ON fra.p3_raw TO fra_api;
        GRANT SELECT,INSERT ON fra.p3_links,fra.p3_job_events TO fra_api;
        GRANT SELECT ON fra.p3_proofs TO fra_model,fra_modeltest;
        ALTER TABLE fra.p3_proofs ENABLE ROW LEVEL SECURITY;
        CREATE POLICY api_proof_read ON fra.p3_proofs FOR SELECT TO fra_api USING (true);
        CREATE POLICY model_proof_read ON fra.p3_proofs FOR SELECT TO fra_model
            USING (namespace='REAL');
        CREATE POLICY modeltest_proof_read ON fra.p3_proofs FOR SELECT TO fra_modeltest
            USING (namespace='TEST');
        ALTER TABLE fra.p3_agent_inputs ENABLE ROW LEVEL SECURITY;
        CREATE POLICY api_projection_read ON fra.p3_agent_inputs TO fra_api USING (true);
        GRANT SELECT ON fra.p3_checkpoints,fra.p3_attempts TO fra_api;
        CREATE POLICY p3_read_admitted ON fra.predictions FOR SELECT TO fra_api
        USING (EXISTS (SELECT 1 FROM fra.p3_proofs p WHERE p.snapshot_id=predictions.snapshot_id));
    """)
    # Existing installations provision P3 logins separately before enabling the worker profile.
    op.execute("""
        CREATE FUNCTION fra.p3_provision_grants() RETURNS void LANGUAGE plpgsql AS $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fra_p3_trusted') THEN
                GRANT INSERT,UPDATE ON fra.p3_sources TO fra_p3_trusted;
                IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='fra'
                    AND tablename='p3_observations' AND policyname='trusted_observations') THEN
                    CREATE POLICY trusted_observations ON fra.p3_observations TO fra_p3_trusted
                        USING (true) WITH CHECK (true);
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='fra'
                    AND tablename='p3_proofs' AND policyname='trusted_proof_write') THEN
                    CREATE POLICY trusted_proof_write ON fra.p3_proofs FOR INSERT TO fra_p3_trusted
                        WITH CHECK (issuer=session_user AND issuer='fra_p3_trusted');
                END IF;
                GRANT INSERT ON fra.p3_raw,fra.p3_observations,fra.p3_proofs,
                    fra.p3_agent_inputs,fra.p3_reports,fra.feature_snapshots TO fra_p3_trusted;
                GRANT SELECT ON fra.team_aliases TO fra_p3_trusted;
                IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='fra'
                    AND tablename='team_aliases' AND policyname='p3_trusted_aliases') THEN
                    CREATE POLICY p3_trusted_aliases ON fra.team_aliases
                    FOR SELECT TO fra_p3_trusted
                        USING (namespace='REAL');
                END IF;
                IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='fra'
                    AND tablename='feature_snapshots' AND policyname='p3_trusted_snapshot') THEN
                    CREATE POLICY p3_trusted_snapshot ON fra.feature_snapshots TO fra_p3_trusted
                    USING (true) WITH CHECK (content#>>'{payload,features,target,mode}'='LIVE'
                                            AND content#>>'{payload,schema_version}'='2');
                END IF;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fra_agent') THEN
                GRANT USAGE ON SCHEMA fra TO fra_agent;
                GRANT SELECT ON fra.p3_agent_inputs,fra.p3_checkpoints,fra.p3_jobs TO fra_agent;
                IF NOT EXISTS (SELECT 1 FROM pg_policies WHERE schemaname='fra'
                    AND tablename='p3_agent_inputs' AND policyname='live_agent_projection') THEN
                    CREATE POLICY live_agent_projection ON fra.p3_agent_inputs
                    FOR SELECT TO fra_agent
                    USING(deadline>clock_timestamp() AND EXISTS (
                        SELECT 1 FROM fra.p3_items i WHERE i.id=p3_agent_inputs.item_id
                        AND i.state='AGENT' AND i.lease_until>clock_timestamp()
                    ));
                END IF;
                GRANT SELECT(id,job_id,state,attempt,lease_until,deadline,updated_at),
                    UPDATE(state,attempt,lease_until,error_code,updated_at)
                    ON fra.p3_items TO fra_agent;
                GRANT SELECT,INSERT,UPDATE ON fra.p3_attempts TO fra_agent;
                GRANT INSERT ON fra.p3_checkpoints,fra.p3_job_events TO fra_agent;
                GRANT SELECT ON fra.p3_checkpoints,fra.p3_attempts TO fra_api;
            END IF;
        END $$;
        REVOKE ALL ON FUNCTION fra.p3_provision_grants() FROM PUBLIC;
        SELECT fra.p3_provision_grants();
    """)


def downgrade() -> None:
    for table in ("match_revisions", "competitions", "seasons"):
        op.execute(f"DROP POLICY p3_eval_cohort ON fra.{table}")
        op.execute(f"REVOKE SELECT ON fra.{table} FROM fra_eval")
    op.execute("DROP FUNCTION fra.p3_provision_grants()")
    op.execute("DROP POLICY p3_read_admitted ON fra.predictions")
    op.execute("DROP POLICY IF EXISTS p3_trusted_snapshot ON fra.feature_snapshots")
    op.execute("""
        DROP POLICY IF EXISTS p3_trusted_aliases ON fra.team_aliases;
        DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fra_p3_trusted') THEN
            REVOKE INSERT ON fra.feature_snapshots FROM fra_p3_trusted;
            REVOKE SELECT ON fra.team_aliases FROM fra_p3_trusted;
        END IF;
        END $$;
    """)
    op.execute("""
        DROP TABLE fra.p3_reports,fra.p3_attempts,fra.p3_checkpoints,fra.p3_agent_inputs,
            fra.p3_proofs,fra.p3_job_events,fra.p3_items,fra.p3_jobs,fra.p3_links,
            fra.p3_observations,fra.p3_raw,fra.p3_sources
    """)
