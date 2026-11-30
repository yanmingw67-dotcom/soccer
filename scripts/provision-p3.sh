#!/bin/sh
set -eu
export FRA_AGENT_PASSWORD="${FRA_AGENT_PASSWORD:-}"
export FRA_P3_TRUSTED_PASSWORD="${FRA_P3_TRUSTED_PASSWORD:-}"
psql -X -v ON_ERROR_STOP=1 -U "${POSTGRES_USER:-fra_bootstrap}" -d "${POSTGRES_DB:-fra}" <<'SQL'
\getenv agent_password FRA_AGENT_PASSWORD
\getenv trusted_password FRA_P3_TRUSTED_PASSWORD
SELECT 'CREATE ROLE fra_agent NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fra_agent') \gexec
SELECT 'CREATE ROLE fra_p3_trusted NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS'
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fra_p3_trusted') \gexec
SELECT format('ALTER ROLE fra_agent LOGIN PASSWORD %L', :'agent_password')
WHERE :'agent_password' <> '' \gexec
SELECT format('ALTER ROLE fra_p3_trusted LOGIN PASSWORD %L', :'trusted_password')
WHERE :'trusted_password' <> '' \gexec
GRANT CONNECT ON DATABASE fra TO fra_agent;
GRANT fra_api TO fra_p3_trusted;
SELECT 'SELECT fra.p3_provision_grants()'
WHERE to_regprocedure('fra.p3_provision_grants()') IS NOT NULL \gexec
SQL
