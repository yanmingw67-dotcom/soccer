#!/usr/bin/env python3
"""Enter the two P3-LIVE data keys privately on a local terminal."""

import getpass
import os
import re
import sys
import tempfile
import warnings
from pathlib import Path


def main() -> int:
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        print("Run this command in your local terminal.", file=sys.stderr)
        return 2
    directory = Path(__file__).resolve().parents[1] / "secrets" / "p3-live"
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / "provider.env"
    keys = ("FRA_P3_FOOTBALL_DATA_KEY", "FRA_P3_API_FOOTBALL_KEY")
    existing = {}
    if path.is_file():
        existing = dict(
            line.split("=", 1) for line in path.read_text().splitlines() if "=" in line
        )
    values = {}
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        for key in keys:
            value = getpass.getpass(f"{key} (blank keeps existing): ").strip() or existing.get(key)
            if not value or not re.fullmatch(r"[A-Za-z0-9._~+\-/=]{8,512}", value):
                print(f"Missing or unsupported key format for {key}. No file changed.",
                      file=sys.stderr)
                return 2
            values[key] = value
    with tempfile.NamedTemporaryFile("w", dir=directory, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            for key, value in values.items():
                stream.write(f"{key}={value}\n")
            stream.flush()
            os.fsync(stream.fileno())
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    print("Both data-key settings saved locally.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
