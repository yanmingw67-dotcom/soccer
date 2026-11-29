SELECT version_num FROM fra.alembic_version;
SELECT system_identifier FROM pg_control_system();
SELECT 'raw_artifacts', count(*), encode(sha256(convert_to(string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM fra.raw_artifacts v WHERE namespace='REAL';
SELECT 'raw_records', count(*), encode(sha256(convert_to(string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM fra.raw_records v WHERE namespace='REAL';
SELECT 'match_results', count(*), encode(sha256(convert_to(string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM fra.match_results v WHERE namespace='REAL';
SELECT 'match_revisions', count(*), encode(sha256(convert_to(string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM fra.match_revisions v WHERE namespace='REAL';
SELECT 'historical_evidence', count(*), encode(sha256(convert_to(string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM fra.historical_evidence v WHERE namespace='REAL';
