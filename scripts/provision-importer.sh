#!/bin/sh
set -eu
: "${FRA_IMPORT_PASSWORD:?set FRA_IMPORT_PASSWORD}"
psql --no-psqlrc --set ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv importer_password FRA_IMPORT_PASSWORD
BEGIN;
SELECT format('CREATE ROLE fra_import LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS', :'importer_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='fra_import') \gexec
GRANT CONNECT ON DATABASE fra TO fra_import;
COMMIT;
SQL
