"""Step 1b - Ingestion: pull daily trending utilization for each cage in raw_current.json.

Uses GET /power/v1/trending (interval 1d). API caps a request at 1 year.
Output: .tmp/raw_trending.json -> {"<ibx>/<levelValue>": [{"datetime": ms, "value": "..."}...]}
"""
from __future__ import annotations

import argparse
import time

from common import RAW_CURRENT, RAW_TRENDING, ApiError, EquinixClient, env, read_json, write_json

DAY_MS = 86_400_000


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=90, help="history window (max 365)")
    ap.add_argument("--interval", default="1d", choices=["recording", "1h", "1d"])
    a = ap.parse_args()
    days = min(a.days, 365)

    current = read_json(RAW_CURRENT)
    client = EquinixClient()
    to_ms = int(time.time() * 1000)
    from_ms = to_ms - days * DAY_MS
    out, errors = {}, []

    for rec in current["records"]:
        acct = rec.get("accountNo") or env("EQUINIX_ACCOUNT_NO", required=True)
        key = f"{rec['ibx']}/{rec['levelValue']}"
        try:
            data = client.trending(acct, rec["ibx"], rec.get("levelType") or current["level"],
                                   rec["levelValue"], a.interval, from_ms, to_ms)
            series = (data.get("payLoad") or {}).get("data") or []
            out[key] = series
            print(f"{key}: {len(series)} points")
        except ApiError as e:
            errors.append({"key": key, "error": str(e)})
            print(f"{key}: FAILED {e}")

    write_json(RAW_TRENDING, {"days": days, "interval": a.interval, "series": out, "errors": errors})


if __name__ == "__main__":
    main()
