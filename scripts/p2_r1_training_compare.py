"""Generate a PostgreSQL comparison of legacy and R1 frozen model observations."""

import argparse
import json
from pathlib import Path
from uuid import UUID


def main() -> None:
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("baseline", type=Path)
    cli.add_argument("epl", type=Path)
    cli.add_argument("bundesliga", type=Path)
    cli.add_argument("scored", type=Path)
    args = cli.parse_args()
    before = json.loads(args.baseline.read_bytes())
    paths = {"epl": args.epl, "bundesliga": args.bundesliga}
    pairs = []
    for league, path in paths.items():
        old = {(r["policy"], r["window"], r["id"]): r for r in before[league]["items"]}
        for row in json.loads(path.read_bytes())["items"]:
            original = old.get((row["policy"], row["window"], row["id"]), {})
            if row.get("snapshot_id") and original.get("snapshot_id"):
                left, right = (str(UUID(r["snapshot_id"])) for r in (original, row))
                pairs.append(f"('{left}'::uuid,'{right}'::uuid)")
    if not pairs:
        raise SystemExit("No comparable snapshots")
    args.scored.write_text(
        "WITH pairs(before_id, after_id) AS (VALUES\n"
        + ",\n".join(pairs)
        + """
),
comparisons AS (
    SELECT older.content#>'{payload,observations}' AS legacy,
           norm.items AS r1
    FROM pairs
    JOIN fra.feature_snapshots older ON older.id=pairs.before_id AND older.namespace='REAL'
    JOIN fra.feature_snapshots newer ON newer.id=pairs.after_id AND newer.namespace='REAL'
    CROSS JOIN LATERAL (
        SELECT coalesce(
          jsonb_agg(item - 'match_id' - 'local_date' ORDER BY position), '[]'
        ) AS items
        FROM jsonb_array_elements(newer.content#>'{payload,features,observations}')
             WITH ORDINALITY AS observations(item,position)
    ) norm
)
SELECT jsonb_build_object(
    'snapshot_pairs', count(*),
    'equal_ordered_model_observations', count(*) FILTER (WHERE legacy=r1),
    'different_ordered_model_observations', count(*) FILTER (WHERE legacy<>r1)
) FROM comparisons;
"""
    )


if __name__ == "__main__":
    main()
