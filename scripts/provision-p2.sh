#!/bin/sh
set -eu

psql --no-psqlrc --set ON_ERROR_STOP=1 --username "${POSTGRES_USER:-fra_bootstrap}" --dbname "${POSTGRES_DB:-fra}" <<'SQL'
\getenv model_password FRA_MODEL_PASSWORD
\getenv eval_password FRA_EVAL_PASSWORD
\getenv test_password FRA_MODELTEST_PASSWORD

BEGIN;
SELECT format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', role)
FROM unnest(ARRAY['fra_model', 'fra_eval', 'fra_modeltest']) AS role
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname=role) \gexec
\if :{?model_password}
ALTER ROLE fra_model LOGIN PASSWORD :'model_password';
\endif
\if :{?eval_password}
ALTER ROLE fra_eval LOGIN PASSWORD :'eval_password';
\endif
\if :{?test_password}
ALTER ROLE fra_modeltest LOGIN PASSWORD :'test_password';
\endif
GRANT CONNECT ON DATABASE fra TO fra_model, fra_eval, fra_modeltest;
GRANT USAGE ON SCHEMA fra TO fra_model, fra_eval, fra_modeltest;
COMMIT;
SQL
