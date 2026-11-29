#!/usr/bin/env bash
# Trusted host runner. Each stage receives only its own database login.
set -euo pipefail
cd "$(dirname "$0")/.."
manifest="${1:?pass a manifest basename from docs/experiments}"
[[ "$manifest" == p2-*-manifest.json && "$manifest" != */* ]]
code="${2:?pass the code commit SHA}"
export FRA_API_PORT="${FRA_API_PORT:-0}"
: "${FRA_ENV:?set path to the private Compose env file}"
: "${FRA_PROJECT:?set the Compose project}"
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
dc() { docker compose --project-name "$FRA_PROJECT" --env-file "$FRA_ENV" "$@"; }
dc run --no-deps --rm -T research backtest-prepare \
    --manifest "/research-docs/experiments/$manifest" \
    --receipts /research-docs/sources/p2-public-push-receipts.json --code-commit "$code" \
    > "$work/safe-plan.jsonl"
dc run --no-deps --rm -T predictor backtest-predict \
    < "$work/safe-plan.jsonl" > "$work/predictions.jsonl"
dc run --no-deps --rm -T evaluator backtest-score < "$work/predictions.jsonl"
