"""Measure time-evidence feasibility of fixed, disjoint data windows; no modeling."""

import json
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from backend.app.config.settings import Settings
from backend.app.db.connection import build_engine
from backend.app.features.pit import PitQuery, inspect_pit
from backend.app.ingest.contracts import POLICY_VERSION, Namespace
from backend.app.ingest.evidence_read import coverage

WINDOWS = (
    ("2024-10-19", "2024-11-03"),
    ("2025-01-14", "2025-01-26"),
    ("2025-03-15", "2025-04-06"),
)


def main() -> None:
    engine = build_engine(Settings())
    facts = json.loads(Path("/input/2024-25.json").read_bytes())["matches"]
    try:
        candidates = coverage(engine, Namespace.REAL, "epl")["targets"]
        output: list[dict[str, Any]] = []
        for start, end in WINDOWS:
            matches = [m for m in facts if start <= m["date"] <= end]
            strict = []
            with_assumption = []
            for target in candidates:
                cutoff: datetime = target["cutoff"]
                if (
                    not start
                    <= cutoff.astimezone(ZoneInfo("Europe/London")).date().isoformat()
                    <= end
                ):
                    continue
                query = PitQuery(target_match_id=target["match_id"], cutoff=cutoff)
                strict.append(len(inspect_pit(engine, query)["results"]))
                relaxed = query.model_copy(update={"policy_version": POLICY_VERSION})
                with_assumption.append(len(inspect_pit(engine, relaxed)["results"]))
            output.append(
                {
                    "start": start,
                    "end": end,
                    "matches_by_round": dict(Counter(m["round"] for m in matches)),
                    "archived_matches": len(matches),
                    "targets_with_prematch_evidence": len(strict),
                    "strict_positive_targets": sum(x > 0 for x in strict),
                    "strict_input_range": [min(strict), max(strict)] if strict else [],
                    "d2_mode_positive_targets": sum(x > 0 for x in with_assumption),
                    "d2_mode_input_range": [min(with_assumption), max(with_assumption)]
                    if with_assumption
                    else [],
                }
            )
        print(json.dumps(output, ensure_ascii=False, sort_keys=True))
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
