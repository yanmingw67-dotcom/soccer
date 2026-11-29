"""Re-extract only evidence fields from the seven public hourly archives."""

import argparse
import gzip
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

REPO = "openfootball/football.json"


def extract(expected, directory):
    try:
        with (
            (directory / expected["archive_url"].rsplit("/", 1)[1]).open("rb")
            if directory
            else urlopen(expected["archive_url"], timeout=45)
        ) as response:
            with gzip.GzipFile(fileobj=response) as archive:
                for line in archive:
                    if expected["id"].encode() not in line:
                        continue
                    event = json.loads(line)
                    if event.get("id") != expected["id"]:
                        continue
                    receipt = {
                        "id": event["id"],
                        "at": event["created_at"],
                        "repo": event["repo"]["name"],
                        "public": event["public"],
                        "head": event["payload"]["head"],
                        "ref": event["payload"]["ref"],
                        "type": event["type"],
                        "archive_url": expected["archive_url"],
                    }
                    if receipt != dict(expected, repo=REPO, type="PushEvent"):
                        return dict(expected, status="MISMATCH")
                    encoded = json.dumps(receipt, separators=(",", ":"), sort_keys=True).encode()
                    return dict(
                        receipt,
                        status="VERIFIED_BY_CODEX",
                        event_line_sha256=hashlib.sha256(line).hexdigest(),
                        receipt_sha256=hashlib.sha256(encoded).hexdigest(),
                    )
        return dict(expected, status="NOT_FOUND")
    except (OSError, KeyError, ValueError) as error:
        return dict(expected, status="BLOCKED", error=str(error))


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, default=Path("docs/sources/p1-r1-public-pushes.json"))
    cli.add_argument("--archives", type=Path)
    opts = cli.parse_args()
    with ThreadPoolExecutor(max_workers=4) as pool:
        receipts = list(
            pool.map(lambda item: extract(item, opts.archives), json.loads(opts.input.read_bytes()))
        )
    print(json.dumps(receipts, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
