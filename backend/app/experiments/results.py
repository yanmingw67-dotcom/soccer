"""Aggregate complete cohorts and calculate paired local-week block intervals."""

from collections import Counter, defaultdict
from itertools import combinations
from statistics import mean
from typing import Any

import numpy as np

from backend.app.modeling.baselines import FAMILIES


def paired(
    items: list[dict[str, Any]],
    baseline: str,
    candidate: str,
    spec: dict[str, Any],
    seed: int,
    native: bool,
) -> dict[str, Any]:
    blocks: defaultdict[str, list[float]] = defaultdict(list)
    for item in items:
        left, right = (item["models"].get(family, {}) for family in (baseline, candidate))
        if not (left.get("metrics") and right.get("metrics")):
            continue
        if native and (
            baseline != left["effective_family"] or candidate != right["effective_family"]
        ):
            continue
        delta = right["metrics"]["nll"] - left["metrics"]["nll"]
        local = item["iso_week"]
        blocks[local].append(delta)
    values = [value for entries in blocks.values() for value in entries]
    result = {
        "pair": f"{candidate}-{baseline}",
        "n": len(values),
        "blocks": len(blocks),
        "mean": mean(values) if values else None,
        "ci95": None,
        "ci_status": "INSUFFICIENT_TIME_BLOCKS",
    }
    if len(blocks) >= spec["minimum_blocks"]:
        ordered = sorted(blocks)
        sums = np.array([sum(blocks[week]) for week in ordered])
        sizes = np.array([len(blocks[week]) for week in ordered])
        rng = np.random.default_rng(seed)
        draws = rng.integers(len(blocks), size=(spec["replicates"], len(blocks)))
        means = sums[draws].sum(axis=1) / sizes[draws].sum(axis=1)
        result.update(ci95=np.quantile(means, [0.025, 0.975]).tolist(), ci_status="ESTIMATED")
    return result


def calibration(scored: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for category, label in enumerate(("home", "draw", "away")):
        bins: defaultdict[int, list[tuple[float, bool]]] = defaultdict(list)
        for result in scored:
            p = result["wdl"][category]
            bins[min(int(p * 10), 9)].append((p, result["actual_wdl"] == category))
        output.extend(
            {
                "wdl": label,
                "bin": idx,
                "n": len(samples),
                "mean_probability": mean(p for p, _ in samples),
                "observed_fraction": mean(y for _, y in samples),
            }
            for idx, samples in sorted(bins.items())
        )
    return output


def averages(records: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "n": len(records),
        "scores": (
            {key: mean(row["metrics"][key] for row in records) for key in records[0]["metrics"]}
            if records
            else {}
        ),
        "calibration": calibration(records),
    }


def summarize(items: list[dict[str, Any]], spec: dict[str, Any], seed: int) -> dict[str, Any]:
    common = [
        item
        for item in items
        if all(item["models"].get(family, {}).get("metrics") for family in FAMILIES)
    ]
    native = [
        item
        for item in common
        if all(item["models"][family]["effective_family"] == family for family in FAMILIES)
    ]
    models = {}
    for family in FAMILIES:
        records = [item["models"].get(family, {}) for item in items]
        scored = [m for m in records if m.get("metrics")]
        predictions = [m for m in records if m.get("prediction_id")]
        overall = averages(scored)
        models[family] = {
            "predicted": len(predictions),
            "scored": overall["n"],
            "archive_denominator": len(items),
            "prediction_coverage": len(predictions) / len(items) if items else None,
            "scores": overall["scores"],
            "three_model_common": averages([item["models"][family] for item in common]),
            "three_model_native_common": averages([item["models"][family] for item in native]),
            "native": sum(m["effective_family"] == family for m in predictions),
            "fallback": sum(m["effective_family"] != family for m in predictions),
            "cold_start": sum(m["cold_start"] for m in predictions),
            "failure_codes": dict(Counter(m["error_code"] for m in records if m.get("error_code"))),
            "calibration": overall["calibration"],
        }
    sample_sizes = [item["observations"] for item in items if item.get("snapshot_id")]
    return {
        "archive": len(items),
        "admitted": len(sample_sizes),
        "rejections": dict(Counter(item["error_code"] for item in items if item.get("error_code"))),
        "training_matches": [min(sample_sizes), max(sample_sizes)] if sample_sizes else [],
        "common_scored": len(common),
        "native_common_scored": len(native),
        "models": models,
        "paired": [
            paired(items, first, second, spec, seed, False)
            for first, second in combinations(FAMILIES, 2)
        ],
        "paired_native": [
            paired(items, first, second, spec, seed, True)
            for first, second in combinations(FAMILIES, 2)
        ],
    }
