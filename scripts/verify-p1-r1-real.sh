#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
input_dir="${1:-data/p1}"
env_file="${2:?provide a local Compose env file}"
project="${3:-fra-p1-real-final}"
export FRA_INPUT_DIR="$(cd "$input_dir" && pwd -P)"
export FRA_API_PORT=0

dc() {
  docker compose --ansi never --project-name "$project" --env-file "$env_file" "$@"
}

db() {
  dc exec -T postgres psql -X -U fra_bootstrap -d fra -At -v ON_ERROR_STOP=1 -c "$1"
}

read_cli() {
  dc run --no-deps --rm -T importer "$@"
}

fingerprint() {
  for table in raw_artifacts raw_records match_results match_revisions; do
    db "SELECT '$table',count(*),encode(sha256(convert_to(string_agg(
          v::text,E'\\n' ORDER BY id),'UTF8')),'hex')
        FROM fra.$table v WHERE namespace='REAL'"
  done
}

report_counts() {
  python3.12 - "$1" <<'PY'
import json
import sys

data = json.load(open(sys.argv[1]))
print(json.dumps(data["seasons"], sort_keys=True))
PY
}

printf '+ python3.12 scripts/p1_r1_evidence.py %s docs/sources/p1-r1-public-pushes.json\n' "$input_dir"
python3.12 scripts/p1_r1_evidence.py "$input_dir" docs/sources/p1-r1-public-pushes.json
printf 'exit=0\n'
cp scripts/p1_r1_windows.py "$input_dir/r1/rolling-windows.py"

printf '+ docker compose up -d --build --wait api (P1 database volume)\n'
dc up -d --build --wait --wait-timeout 90 api
printf 'exit=0\n'
printf '+ psql fingerprints before; importer evidence-coverage\n'
fingerprint > "$input_dir/r1/raw-before.txt"
cat "$input_dir/r1/raw-before.txt"
read_cli evidence-coverage > "$input_dir/r1/before.json"
report_counts "$input_dir/r1/before.json"
printf 'exit=0\n'

printf '+ importer evidence-import --packet /input/r1/evidence-packet.json\n'
read_cli evidence-import --packet /input/r1/evidence-packet.json > "$input_dir/r1/import.json"
cat "$input_dir/r1/import.json"
printf 'exit=0\n'
printf '+ importer evidence-import --packet /input/r1/evidence-packet.json (repeat)\n'
read_cli evidence-import --packet /input/r1/evidence-packet.json > "$input_dir/r1/repeat.json"
cat "$input_dir/r1/repeat.json"
printf 'exit=0\n'
python3.12 - "$input_dir/r1/import.json" "$input_dir/r1/repeat.json" <<'PY'
import json
import sys

first, repeat = [json.load(open(path)) for path in sys.argv[1:]]
assert not first["rejected"] and not repeat["rejected"]
assert repeat["counts"] == {"reused": sum(first["counts"].values())}
PY

printf '+ psql fingerprints after; compare; importer evidence-coverage\n'
fingerprint > "$input_dir/r1/raw-after.txt"
cat "$input_dir/r1/raw-after.txt"
cmp "$input_dir/r1/raw-before.txt" "$input_dir/r1/raw-after.txt"
read_cli evidence-coverage > "$input_dir/r1/after.json"
report_counts "$input_dir/r1/after.json"
printf 'exit=0\n'

printf '+ docker compose run --no-deps --rm -T --entrypoint python -e PYTHONPATH=/app importer /input/r1/rolling-windows.py\n'
dc run --no-deps --rm -T --entrypoint python -e PYTHONPATH=/app importer \
  /input/r1/rolling-windows.py > "$input_dir/r1/windows.json"
python3.12 -m json.tool "$input_dir/r1/windows.json"
printf 'exit=0\n'
