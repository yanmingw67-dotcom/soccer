"""Validate preregistered experiment inputs before any research stage executes."""

import re
from datetime import date, datetime, timedelta
from typing import Any

from backend.app.features.pit import STRICT_POLICY
from backend.app.ingest.contracts import POLICY_VERSION, InputError, Namespace, utc
from backend.app.modeling.baselines import CONFIG, FAMILIES, VERSION

BOOTSTRAP = {
    "unit": "local_iso_week",
    "replicates": 4000,
    "minimum_blocks": 8,
    "interval": "percentile_95",
    "contrasts": ["B1-B0", "B2-B0", "B2-B1"],
}
SECONDARY = [
    "wdl_log_loss",
    "brier",
    "wdl_accuracy",
    "top1",
    "top3",
    "top5",
    "home_mae",
    "away_mae",
    "total_mae",
    "calibration",
    "coverage",
    "cold_start",
    "fallback",
]


def validate_manifest(manifest: dict[str, Any], namespace: Namespace) -> None:
    if manifest["namespace"] != namespace:
        raise InputError("BACKTEST_NAMESPACE_MISMATCH")
    if (
        manifest["version"] != 1
        or manifest["configuration"] != CONFIG
        or manifest["parameter_version"] != VERSION
        or tuple(manifest["families"]) != FAMILIES
        or manifest["bootstrap"] != BOOTSTRAP
        or manifest["seed"] != 72189
        or manifest["primary"] != "exact_score_nll"
        or manifest["secondary"] != SECONDARY
        or manifest["training"] != "expanding_same_competition_visible_regulation_results_only"
        or manifest["cutoff_rule"] != "exact_utc_kickoff_prematch_schedule_matching_final_archive"
        or manifest["mode"] != "HISTORICAL_REPLAY"
        or manifest["formal_holdout"] is not None
        or manifest["receipt_catalog"] != "docs/sources/p2-public-push-receipts.json"
        or manifest["source_pin"] != "e6744429ee395bc86f247348c6184bb08d4eb361"
    ):
        raise InputError("BACKTEST_CONFIG_NOT_PREREGISTERED")
    policies = manifest["policies"]
    if (
        policies not in ([STRICT_POLICY], [STRICT_POLICY, POLICY_VERSION])
        or POLICY_VERSION in policies
        and (manifest["competition"] != "epl" or manifest["season"] not in {"2023-24", "2024-25"})
    ):
        raise InputError("BACKTEST_POLICY_NOT_APPROVED")
    season = manifest["season"]
    if not re.fullmatch(r"20\d\d-\d\d", season):
        raise InputError("BACKTEST_INVALID_SEASON")
    year = int(season[:4])
    if int(season[5:]) != (year + 1) % 100:
        raise InputError("BACKTEST_INVALID_SEASON")
    ranges = []
    seen = set()
    windows = manifest["windows"]
    if not 1 <= len(windows) <= 30:
        raise InputError("BACKTEST_INVALID_WINDOWS")
    as_of = utc(datetime.fromisoformat(manifest["label_as_of"]))
    for window in windows:
        key = window["id"]
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", key) or key in seen:
            raise InputError("BACKTEST_INVALID_WINDOW_ID")
        seen.add(key)
        start, end = (date.fromisoformat(window[k]) for k in ("start", "end"))
        if not date(year, 7, 1) <= start <= end <= date(year + 1, 6, 30):
            raise InputError("BACKTEST_INVALID_WINDOWS")
        if (end + timedelta(days=1)) > (as_of - timedelta(hours=12)).date():
            raise InputError("BACKTEST_AS_OF_BEFORE_WINDOWS")
        ranges.append((start, end))
    for left, right in zip(ranges, ranges[1:], strict=False):
        if left[1] >= right[0]:
            raise InputError("BACKTEST_OVERLAPPING_OR_UNORDERED_WINDOWS")
