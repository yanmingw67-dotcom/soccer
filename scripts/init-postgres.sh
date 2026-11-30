#!/bin/sh
set -eu

psql --no-psqlrc --set ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv migration_password FRA_MIGRATION_PASSWORD
\getenv api_password FRA_DB_PASSWORD

BEGIN;
CREATE ROLE fra_migrator LOGIN PASSWORD :'migration_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE ROLE fra_api LOGIN PASSWORD :'api_password'
  NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
REVOKE ALL ON DATABASE fra FROM PUBLIC;
GRANT CONNECT ON DATABASE fra TO fra_migrator, fra_api;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA fra AUTHORIZATION fra_migrator;
COMMIT;
SQL
/opt/fra/provision-importer.sh
/opt/fra/provision-p2.sh

/opt/fra/provision-p3.sh
