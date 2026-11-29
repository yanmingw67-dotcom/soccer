-- Compare identical P1 rows before and after P2, even after new sources have been appended.
SELECT version_num FROM fra.alembic_version;
SELECT system_identifier FROM pg_control_system();
WITH legacy_source AS (
  SELECT id FROM fra.data_sources WHERE namespace='REAL' AND source_key='openfootball'
), artifacts AS (
  SELECT v.* FROM fra.raw_artifacts v WHERE namespace='REAL'
  AND source_id IN (SELECT id FROM legacy_source)
), records AS (
  SELECT v.* FROM fra.raw_records v JOIN fra.import_batches b
  ON (b.namespace,b.id)=(v.namespace,v.batch_id)
  WHERE v.namespace='REAL' AND b.artifact_id IN (SELECT id FROM artifacts)
), results AS (
  SELECT v.* FROM fra.match_results v
  WHERE v.namespace='REAL' AND v.raw_id IN (SELECT id FROM records)
), schedules AS (
  SELECT v.* FROM fra.match_revisions v
  WHERE v.namespace='REAL' AND v.raw_id IN (SELECT id FROM records)
), evidence AS (
  SELECT v.* FROM fra.historical_evidence v
  WHERE v.namespace='REAL' AND v.source_id IN (SELECT id FROM legacy_source)
)
SELECT 'raw_artifacts', count(*), encode(sha256(convert_to(
  string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM artifacts v
UNION ALL SELECT 'raw_records', count(*), encode(sha256(convert_to(
  string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM records v
UNION ALL SELECT 'match_results', count(*), encode(sha256(convert_to(
  string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM results v
UNION ALL SELECT 'match_revisions', count(*), encode(sha256(convert_to(
  string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM schedules v
UNION ALL SELECT 'historical_evidence', count(*), encode(sha256(convert_to(
  string_agg(v::text,E'\n' ORDER BY id),'UTF8')),'hex') FROM evidence v;
