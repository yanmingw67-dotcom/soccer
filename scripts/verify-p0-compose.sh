#!/usr/bin/env bash
# P0 regression coverage runs together with the P1 database and lifecycle suite.
exec bash "$(dirname "$0")/verify-p1-compose.sh" "$@"
