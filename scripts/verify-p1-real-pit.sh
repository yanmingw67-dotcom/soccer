#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
input_dir="${1:-data/p1}"
env_file="${2:?provide the local Compose env file}"
project="${3:-fra-p1-real}"
export FRA_INPUT_DIR="$(cd "$input_dir" && pwd -P)"
export FRA_API_PORT=0
dc() {
  docker compose --ansi never --project-name "$project" --env-file "$env_file" "$@"
}

target_id() {
  dc exec -T postgres psql -X -U fra_bootstrap -d fra -At -v ON_ERROR_STOP=1 -c "
      SELECT m.id FROM fra.matches m JOIN fra.seasons s ON (s.namespace,s.id)=(m.namespace,m.season_id)
      JOIN fra.teams h ON (h.namespace,h.id)=(m.namespace,m.home_id)
      JOIN fra.teams a ON (a.namespace,a.id)=(m.namespace,m.away_id)
      WHERE m.namespace='REAL' AND s.season_key='$1' AND h.team_key='$2' AND a.team_key='$3'"
}

probe() {
  local path="$1" expected_exit="$2" expected_count="$3" expected_error="$4"
  shift 4
  local status=0
  printf '+ dc run --no-deps --rm -T importer pit-inspect %s\n' "$*"
  dc run --no-deps --rm -T importer pit-inspect "$@" > "$path" || status=$?
  printf 'exit=%s\n' "$status"
  test "$status" -eq "$expected_exit"
  python3.12 - "$path" "$expected_count" "$expected_error" <<'PY'
import json
import sys
from pathlib import Path

data = json.loads(Path(sys.argv[1]).read_text())
error = sys.argv[3]
if error:
    assert data["error_code"] == error
    print(json.dumps(data))
else:
    inputs = data["results"]
    assert len(inputs) == int(sys.argv[2])
    print(json.dumps({
        "cutoff": data["query"]["cutoff"], "policy_version": data["query"]["policy_version"],
        "mode": data["query"]["mode"], "namespace": data["query"]["namespace"],
        "result_count": len(inputs),
        "availability_bases": sorted({row["availability_basis"] for row in inputs}),
        "input_sha256": data["input_sha256"], "target_schedule_ref": data["target"]["schedule"]["id"],
        "input_refs": [row["id"] for row in inputs], "runtime": data["runtime"],
    }))
PY
}

for season in 2023-24 2024-25; do
  if [[ "$season" == 2023-24 ]]; then
    match="$(target_id "$season" manchester-united-fc wolverhampton-wanderers-fc)"
    cutoff="2023-08-14T19:00:00Z"
    after="2023-08-14T19:00:00.000001Z"
    eligible=6
  else
    match="$(target_id "$season" leicester-city-fc tottenham-hotspur-fc)"
    cutoff="2024-08-19T19:00:00Z"
    after="2024-08-19T19:00:00.000001Z"
    eligible=16
  fi
  test "${#match}" -eq 36
  args=(--match-id "$match" --cutoff "$cutoff" --competition epl)
  probe "$input_dir/$season.pit.strict.json" 0 0 "" "${args[@]}" --policy-version p1-strict-v1
  probe "$input_dir/$season.pit.conservative.json" 0 "$eligible" "" "${args[@]}" --policy-version p1-v1
  probe "$input_dir/$season.pit.repeat.json" 0 "$eligible" "" "${args[@]}" --policy-version p1-v1
  python3.12 - "$input_dir/$season.pit.conservative.json" "$input_dir/$season.pit.repeat.json" <<'PY'
import json
import sys
from pathlib import Path
first, second = [json.loads(Path(path).read_text()) for path in sys.argv[1:]]
assert first["input_sha256"] == second["input_sha256"]
print("repeat input_sha256 matched")
PY
  probe "$input_dir/$season.pit.live.json" 2 0 PIT_UNKNOWN_TARGET_SCHEDULE "${args[@]}" --mode LIVE
  probe "$input_dir/$season.pit.late.json" 2 0 PIT_AFTER_KICKOFF --match-id "$match" --cutoff "$after"
done
