"""Store sourced historical results and immutable point-in-time revisions."""

from alembic import op

revision = "0002_p1_history"
down_revision = "0001_p0_baseline"
branch_labels = None
depends_on = None

TABLES = {
    "data_sources": """
        source_key text NOT NULL, name text NOT NULL, terms_status text NOT NULL,
        terms_ref text NOT NULL, verified_at timestamptz NOT NULL, allowed_use text NOT NULL,
        coverage text NOT NULL, enabled boolean NOT NULL,
        UNIQUE (namespace, source_key),
        CHECK (terms_status IN ('APPROVED','UNKNOWN','RESTRICTED','FIXTURE')),
        CHECK ((namespace = 'REAL' AND terms_status <> 'FIXTURE') OR
               (namespace <> 'REAL' AND terms_status = 'FIXTURE'))
    """,
    "raw_artifacts": """
        source_id uuid NOT NULL, uri text NOT NULL, filename text NOT NULL,
        sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
        byte_size bigint NOT NULL CHECK (byte_size > 0), storage_key text NOT NULL,
        observed_at timestamptz NOT NULL, fetched_at timestamptz,
        metadata jsonb NOT NULL, UNIQUE (namespace,source_id,uri,sha256,observed_at),
        FOREIGN KEY (namespace,source_id) REFERENCES fra.data_sources(namespace,id),
        CHECK (fetched_at IS NULL OR fetched_at <= observed_at)
    """,
    "import_batches": """
        artifact_id uuid NOT NULL, adapter text NOT NULL, parser_version text NOT NULL,
        manifest_hash text NOT NULL, manifest jsonb NOT NULL, idem_key text NOT NULL,
        state text NOT NULL CHECK (state IN ('RUNNING','SUCCEEDED','PARTIAL','FAILED')),
        started_at timestamptz NOT NULL, finished_at timestamptz, counts jsonb NOT NULL,
        error_code text, UNIQUE (namespace,idem_key),
        FOREIGN KEY (namespace,artifact_id) REFERENCES fra.raw_artifacts(namespace,id),
        CHECK ((state = 'RUNNING') = (finished_at IS NULL))
    """,
    "import_attempts": """
        batch_id uuid NOT NULL, state text NOT NULL, attempted_at timestamptz NOT NULL,
        error_code text,
        FOREIGN KEY (namespace,batch_id) REFERENCES fra.import_batches(namespace,id)
    """,
    "raw_records": """
        batch_id uuid NOT NULL, line_number integer NOT NULL CHECK (line_number >= 2),
        line_hash text NOT NULL CHECK (line_hash ~ '^[0-9a-f]{64}$'), cells jsonb NOT NULL,
        UNIQUE (namespace,batch_id,line_number), UNIQUE (namespace,batch_id,id),
        FOREIGN KEY (namespace,batch_id) REFERENCES fra.import_batches(namespace,id)
    """,
    "competitions": """
        competition_key text NOT NULL, country text NOT NULL, format text NOT NULL,
        UNIQUE (namespace,competition_key)
    """,
    "seasons": """
        competition_id uuid NOT NULL, season_key text NOT NULL, starts_on date NOT NULL,
        ends_on date NOT NULL, expected_matches integer CHECK (expected_matches > 0),
        UNIQUE (namespace,competition_id,season_key), UNIQUE (namespace,competition_id,id),
        FOREIGN KEY (namespace,competition_id) REFERENCES fra.competitions(namespace,id),
        CHECK (starts_on <= ends_on)
    """,
    "source_seasons": """
        source_id uuid NOT NULL, provider_competition text NOT NULL, provider_season text NOT NULL,
        season_id uuid NOT NULL, UNIQUE (namespace,source_id,provider_competition,provider_season),
        FOREIGN KEY (namespace,source_id) REFERENCES fra.data_sources(namespace,id),
        FOREIGN KEY (namespace,season_id) REFERENCES fra.seasons(namespace,id)
    """,
    "teams": """
        team_key text NOT NULL, name text NOT NULL, UNIQUE (namespace,team_key)
    """,
    "team_aliases": """
        source_id uuid NOT NULL, competition_id uuid NOT NULL, team_id uuid NOT NULL,
        alias text NOT NULL, normalized text NOT NULL, valid_from date NOT NULL,
        valid_to date NOT NULL, reviewed_by text NOT NULL, evidence text NOT NULL,
        recorded_at timestamptz NOT NULL,
        review_status text NOT NULL CHECK (review_status='APPROVED'),
        UNIQUE (namespace,source_id,competition_id,normalized,team_id,valid_from,valid_to),
        FOREIGN KEY (namespace,source_id) REFERENCES fra.data_sources(namespace,id),
        FOREIGN KEY (namespace,competition_id) REFERENCES fra.competitions(namespace,id),
        FOREIGN KEY (namespace,team_id) REFERENCES fra.teams(namespace,id),
        CHECK (valid_from <= valid_to)
    """,
    "matches": """
        competition_id uuid NOT NULL, season_id uuid NOT NULL, home_id uuid NOT NULL,
        away_id uuid NOT NULL, CHECK (home_id <> away_id),
        UNIQUE (namespace,season_id,home_id,away_id),
        FOREIGN KEY (namespace,competition_id,season_id)
            REFERENCES fra.seasons(namespace,competition_id,id),
        FOREIGN KEY (namespace,home_id) REFERENCES fra.teams(namespace,id),
        FOREIGN KEY (namespace,away_id) REFERENCES fra.teams(namespace,id)
    """,
    "match_source_links": """
        source_id uuid NOT NULL, match_id uuid NOT NULL, source_match_key text NOT NULL,
        strategy text NOT NULL, raw_id uuid NOT NULL,
        UNIQUE (namespace,source_id,source_match_key), UNIQUE (namespace,source_id,match_id),
        FOREIGN KEY (namespace,source_id) REFERENCES fra.data_sources(namespace,id),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id),
        FOREIGN KEY (namespace,raw_id) REFERENCES fra.raw_records(namespace,id)
    """,
    "match_revisions": """
        match_id uuid NOT NULL, raw_id uuid NOT NULL,
        revision integer NOT NULL CHECK (revision > 0),
        local_date date NOT NULL, source_timezone text NOT NULL, kickoff_utc timestamptz,
        time_precision text NOT NULL CHECK (time_precision IN ('DATE','MINUTE')),
        venue text, neutral boolean, status text NOT NULL,
        event_at timestamptz, available_at timestamptz, observed_at timestamptz NOT NULL,
        availability_basis text NOT NULL, evidence text,
        UNIQUE (namespace,match_id,revision),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id),
        FOREIGN KEY (namespace,raw_id) REFERENCES fra.raw_records(namespace,id),
        CHECK ((kickoff_utc IS NULL) = (time_precision = 'DATE')),
        CHECK (status IN ('SCHEDULED','POSTPONED','CANCELLED','ABANDONED',
                          'FINISHED','AWARDED','UNKNOWN')),
        CHECK (availability_basis IN ('UNKNOWN','PUBLISHED','FIRST_OBSERVED')),
        CHECK ((available_at IS NULL) = (availability_basis = 'UNKNOWN')),
        CHECK (available_at IS NULL OR (available_at <= observed_at AND length(evidence) > 0
              AND evidence IS NOT NULL))
    """,
    "match_results": """
        match_id uuid NOT NULL, raw_id uuid NOT NULL,
        revision integer NOT NULL CHECK (revision > 0),
        local_date date NOT NULL, source_timezone text NOT NULL, kickoff_utc timestamptz,
        goals_home integer CHECK (goals_home >= 0), goals_away integer CHECK (goals_away >= 0),
        status text NOT NULL, event_at timestamptz, available_at timestamptz,
        observed_at timestamptz NOT NULL, availability_basis text NOT NULL, evidence text,
        policy_version text, UNIQUE (namespace,match_id,revision),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id),
        FOREIGN KEY (namespace,raw_id) REFERENCES fra.raw_records(namespace,id),
        CHECK (status IN ('FINISHED','CANCELLED','ABANDONED','AWARDED','UNKNOWN',
                          'SCHEDULED','POSTPONED')),
        CHECK ((status = 'FINISHED' AND goals_home IS NOT NULL AND goals_away IS NOT NULL)
            OR (status <> 'FINISHED' AND goals_home IS NULL AND goals_away IS NULL)),
        CHECK (availability_basis IN ('UNKNOWN','PUBLISHED','FIRST_OBSERVED',
                                      'CONSERVATIVE_ASSUMPTION')),
        CHECK ((available_at IS NULL) = (availability_basis = 'UNKNOWN')),
        CHECK (available_at IS NULL OR (available_at <= observed_at AND length(evidence) > 0
              AND evidence IS NOT NULL)),
        CHECK ((policy_version IS NOT NULL) = (availability_basis = 'CONSERVATIVE_ASSUMPTION'))
    """,
    "match_observations": """
        match_id uuid NOT NULL, team_id uuid, raw_id uuid NOT NULL,
        feature_name text NOT NULL CHECK (feature_name IN ('post_match_xg','closing_odds',
                     'lineup','post_match_shots','half_time_score')),
        value jsonb NOT NULL, unit text NOT NULL, quality text NOT NULL,
        revision integer NOT NULL CHECK (revision > 0), event_at timestamptz,
        available_at timestamptz, observed_at timestamptz NOT NULL,
        UNIQUE NULLS NOT DISTINCT (namespace,match_id,team_id,feature_name,revision),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id),
        FOREIGN KEY (namespace,team_id) REFERENCES fra.teams(namespace,id),
        FOREIGN KEY (namespace,raw_id) REFERENCES fra.raw_records(namespace,id)
    """,
    "data_issues": """
        batch_id uuid NOT NULL, raw_id uuid, match_id uuid,
        code text NOT NULL, severity text NOT NULL, fields jsonb NOT NULL,
        review_status text NOT NULL, reviewer text, reason text,
        FOREIGN KEY (namespace,batch_id) REFERENCES fra.import_batches(namespace,id),
        FOREIGN KEY (namespace,batch_id,raw_id)
            REFERENCES fra.raw_records(namespace,batch_id,id),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id)
    """,
    "row_outcomes": """
        raw_id uuid NOT NULL, match_id uuid, disposition text NOT NULL,
        UNIQUE (namespace,raw_id), UNIQUE (namespace,raw_id,match_id),
        FOREIGN KEY (namespace,raw_id) REFERENCES fra.raw_records(namespace,id),
        FOREIGN KEY (namespace,match_id) REFERENCES fra.matches(namespace,id),
        CHECK (disposition IN ('CREATED','EXISTING','REVISED','DUPLICATE','QUARANTINED'))
    """,
    "quality_reports": """
        batch_id uuid NOT NULL, generated_at timestamptz NOT NULL,
        snapshot_sha text NOT NULL, report jsonb NOT NULL, version integer NOT NULL,
        UNIQUE (namespace,batch_id,version),
        FOREIGN KEY (namespace,batch_id) REFERENCES fra.import_batches(namespace,id)
    """,
}

EVIDENCE_TABLES = ("match_source_links", "match_revisions", "match_results", "match_observations")

API_TABLES = (
    "data_sources",
    "quality_reports",
    "import_batches",
    "matches",
    "competitions",
    "seasons",
    "teams",
    "match_revisions",
    "match_results",
    "match_source_links",
)
API_COLUMNS = {
    "raw_records": "namespace,id,batch_id,line_number,line_hash",
    "raw_artifacts": "namespace,id,source_id,sha256,byte_size",
}


def upgrade() -> None:
    for name, body in TABLES.items():
        op.execute(f"""
            CREATE TABLE fra.{name} (
                id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                namespace text NOT NULL CHECK (namespace IN ('REAL','SIMULATED','TEST')),
                UNIQUE (namespace,id), {body}
            )
        """)
        op.execute(f"ALTER TABLE fra.{name} ENABLE ROW LEVEL SECURITY")
        op.execute(f"""
            CREATE POLICY importer ON fra.{name} TO fra_import USING (true) WITH CHECK (true)
        """)
        op.execute(f"GRANT SELECT, INSERT ON fra.{name} TO fra_import")
        if name in API_TABLES or name in API_COLUMNS:
            op.execute(f"""
                CREATE POLICY real_read ON fra.{name} FOR SELECT TO fra_api
                USING (namespace = 'REAL')
            """)
            columns = f" ({API_COLUMNS[name]})" if name in API_COLUMNS else ""
            op.execute(f"GRANT SELECT{columns} ON fra.{name} TO fra_api")

    for table in EVIDENCE_TABLES:
        op.execute(f"""
            ALTER TABLE fra.{table} ADD CONSTRAINT raw_match_outcome
            FOREIGN KEY (namespace,raw_id,match_id)
            REFERENCES fra.row_outcomes(namespace,raw_id,match_id) DEFERRABLE INITIALLY DEFERRED
        """)
    op.execute("""
        CREATE FUNCTION fra.p1_check_source() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM fra.data_sources
                WHERE (namespace,id)=(NEW.namespace,NEW.source_id) AND enabled
                  AND (namespace<>'REAL' OR
                       (terms_status='APPROVED' AND verified_at<=NEW.observed_at))
            ) THEN
                RAISE EXCEPTION 'source not authorized' USING ERRCODE = '23000';
            END IF;
            RETURN NEW;
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER authorized_source BEFORE INSERT ON fra.raw_artifacts
        FOR EACH ROW EXECUTE FUNCTION fra.p1_check_source()
    """)
    op.execute("GRANT USAGE ON SCHEMA fra TO fra_api, fra_import")
    op.execute("GRANT SELECT ON fra.alembic_version TO fra_api")
    op.execute("""
        GRANT UPDATE (state,finished_at,counts,error_code) ON fra.import_batches TO fra_import
    """)
    op.execute("""
        CREATE FUNCTION fra.p1_reject_mutation() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN RAISE EXCEPTION 'immutable P1 evidence' USING ERRCODE = '23000'; END;
        $$
    """)
    for name in (
        "raw_artifacts",
        "raw_records",
        "match_revisions",
        "match_results",
        "match_observations",
        "match_source_links",
        "row_outcomes",
        "team_aliases",
        "quality_reports",
    ):
        op.execute(f"""
            CREATE TRIGGER immutable BEFORE UPDATE OR DELETE ON fra.{name}
            FOR EACH ROW EXECUTE FUNCTION fra.p1_reject_mutation()
        """)
    op.execute("""
        CREATE FUNCTION fra.p1_batch_transition() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NOT (OLD.state = 'RUNNING' AND NEW.state IN ('SUCCEEDED','PARTIAL','FAILED')
                    OR OLD.state = 'FAILED' AND NEW.state = 'RUNNING') THEN
                RAISE EXCEPTION 'invalid batch transition' USING ERRCODE = '23000';
            END IF;
            RETURN NEW;
        END; $$
    """)
    op.execute("""
        CREATE TRIGGER transitions BEFORE UPDATE ON fra.import_batches
        FOR EACH ROW EXECUTE FUNCTION fra.p1_batch_transition()
    """)
    for table in ("match_results", "match_revisions", "match_observations"):
        op.execute(f"""
            CREATE INDEX {table}_pit ON fra.{table} (namespace,match_id,available_at DESC)
        """)
    for side in ("home_id", "away_id"):
        op.execute(f"CREATE INDEX matches_{side} ON fra.matches(namespace,{side},competition_id)")
    op.execute("""
        CREATE INDEX aliases_lookup ON fra.team_aliases
        (namespace,source_id,competition_id,normalized,valid_from,valid_to)
    """)
    op.execute("CREATE INDEX issues_batch ON fra.data_issues(namespace,batch_id)")


def downgrade() -> None:
    for table in EVIDENCE_TABLES:
        op.execute(f"ALTER TABLE fra.{table} DROP CONSTRAINT raw_match_outcome")
    for name in reversed(TABLES):
        op.execute(f"DROP TABLE fra.{name}")
    op.execute("DROP FUNCTION fra.p1_reject_mutation()")
    op.execute("DROP FUNCTION fra.p1_check_source()")
    op.execute("DROP FUNCTION fra.p1_batch_transition()")
    op.execute("REVOKE SELECT ON fra.alembic_version FROM fra_api")
    op.execute("REVOKE USAGE ON SCHEMA fra FROM fra_api, fra_import")
