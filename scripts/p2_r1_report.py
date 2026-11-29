"""Export fold-sized audit files and compare reruns to the immutable P2 report."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from typing import Any

from backend.app.ingest.contracts import json_text

FAMILIES = ("B0", "B1", "B2")


def load(path: Path) -> dict[str, Any]:
    return dict(json.loads(path.read_bytes()))


def experiment_key(row: dict[str, Any]) -> tuple[str, str, str]:
    return row["policy"], row["window"], row["id"]


def metric_delta(left: dict[str, Any], right: dict[str, Any]) -> float:
    if set(left) != set(right):
        raise ValueError("unequal score metric sets")
    return max(abs(a - right[key]) for key, a in left.items())


def compare(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> dict[str, Any]:
    old = {experiment_key(r): r for r in before}
    new = {experiment_key(r): r for r in after}
    counter: Counter[str] = Counter()
    max_delta: dict[str, float] = {}
    details = []
    for key in sorted(old.keys() | new.keys()):
        a, b = old.get(key, {}), new.get(key, {})
        changed = {
            field: [a.get(field), b.get(field)]
            for field in ("observations", "error_code", "schedule_ref")
            if a.get(field) != b.get(field)
        }
        counter["target_admission_changes"] += bool(a.get("snapshot_id")) != bool(
            b.get("snapshot_id")
        )
        counter["training_count_changes"] += a.get("observations") != b.get("observations")
        counter["input_hash_changed"] += (
            a.get("input_sha256") != b.get("input_sha256")
            and bool(a.get("snapshot_id"))
            and bool(b.get("snapshot_id"))
        )
        if changed:
            details.append({"key": key, "changes": changed})
        for family in FAMILIES:
            p = a.get("models", {}).get(family, {})
            q = b.get("models", {}).get(family, {})
            if p.get("prediction_id") and q.get("prediction_id"):
                counter["predictions_compared"] += 1
                counter["distribution_hash_changed"] += (
                    p["distribution_sha256"] != q["distribution_sha256"]
                )
                counter["parameter_hash_changed"] += (
                    p["parameters_sha256"] != q["parameters_sha256"]
                )
                counter["distribution_id_changed"] += p["prediction_id"] != q["prediction_id"]
            if p.get("metrics") and q.get("metrics"):
                counter["evaluations_compared"] += 1
                counter["evaluation_id_changed"] += p["evaluation_id"] != q["evaluation_id"]
                counter["label_revision_changed"] += p["result_id"] != q["result_id"]
                for metric, value in p["metrics"].items():
                    max_delta[metric] = max(
                        max_delta.get(metric, 0.0), abs(value - q["metrics"][metric])
                    )
                if metric_delta(p["metrics"], q["metrics"]) > 1e-12:
                    details.append(
                        {
                            "key": key,
                            "model": family,
                            "before_metrics": p["metrics"],
                            "after_metrics": q["metrics"],
                        }
                    )
    return {
        "archive_before": len(old),
        "archive_after": len(new),
        "targets_only_before": sorted(old.keys() - new.keys()),
        "targets_only_after": sorted(new.keys() - old.keys()),
        "counts": dict(counter),
        "max_abs_metric_delta": max_delta,
        "changes": details,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--epl", type=Path, required=True)
    parser.add_argument("--bundesliga", type=Path, required=True)
    parser.add_argument("--reports", type=Path, default=Path("reports"))
    args = parser.parse_args()
    baseline = load(args.baseline)
    folder = args.reports / "p2-r1-audit"
    folder.mkdir(exist_ok=True, parents=True)
    hashes = []
    output = {
        "status": "OBSERVED_RESEARCH",
        "formal_winner_validation": "BLOCKED",
        "experiments": {},
    }
    for league in ("epl", "bundesliga"):
        old, new = baseline[league], load(getattr(args, league))
        comparison = {}
        for policy in new["policies"]:
            policy_label = "strict" if policy == "p1-strict-v1" else "d2"
            for window in new["policies"][policy]["windows"]:
                after = [r for r in new["items"] if (r["policy"], r["window"]) == (policy, window)]
                before = [r for r in old["items"] if (r["policy"], r["window"]) == (policy, window)]
                file = folder / f"{league}-{policy_label}-{window.lower()}.jsonl"
                file.write_text("".join(json_text(record) + "\n" for record in after))
                checksum = hashlib.sha256(file.read_bytes()).hexdigest()
                hashes.append({"path": file.name, "rows": len(after), "sha256": checksum})
                comparison[f"{policy}/{window}"] = compare(before, after)
            comparison[f"{policy}/overall"] = compare(
                [r for r in old["items"] if r["policy"] == policy],
                [r for r in new["items"] if r["policy"] == policy],
            )
        output["experiments"][league] = {
            "before_run_id": old["run_id"],
            "before_code_commit": old["code_commit"],
            "queue_hash_equal": old["queue_sha256"] == new["queue_sha256"],
            "manifest_hash_equal": old["manifest_sha256"] == new["manifest_sha256"],
            "after": {k: v for k, v in new.items() if k != "items"},
            "comparison": comparison,
        }
    (folder / "SHA256SUMS").write_text(
        "".join(f"{entry['sha256']}  {entry['path']}\n" for entry in hashes)
    )
    output["audit_files"] = hashes
    (args.reports / "P2_R1_RESULTS.json").write_text(
        json.dumps(output, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    )


if __name__ == "__main__":
    main()
