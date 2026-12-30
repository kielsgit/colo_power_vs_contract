"""Test helper: write synthetic raw_current.json / raw_trending.json in the Equinix API shape.

Lets the Evaluator, Advisor and publish steps be exercised without API credentials.
Covers every status path. Never use for real reporting - output is clearly marked SAMPLE.
"""
from __future__ import annotations

import random
import time

from common import RAW_CURRENT, RAW_TRENDING, write_json

DAY_MS = 86_400_000
# (ibx, cage, limit kVA, current %, growth %/month, peak bump %, primary/redundant skew)
CASES = [
    ("SV1", "SV1:01:000101", 120.0, 93.0, 0.5, 3.0, 0.05),   # CRITICAL
    ("NY4", "NY4:02:000202", 200.0, 84.0, 1.8, 2.0, 0.30),   # WARNING, heading to critical, imbalanced
    ("DC2", "DC2:01:000303", 80.0, 66.0, 2.5, 4.0, 0.05),    # AT_RISK by forecast
    ("CH1", "CH1:03:000404", 150.0, 55.0, 0.0, 18.0, 0.02),  # HEALTHY but spiky
    ("DA1", "DA1:01:000505", 60.0, 40.0, -0.4, 2.0, 0.05),   # HEALTHY, declining
    ("LD5", "LD5:01:000606", None, 0.0, 0.0, 0.0, 0.0),      # NO_CONTRACT_DATA
]


def main() -> None:
    random.seed(7)
    now = int(time.time() * 1000)
    records, series = [], {}
    for ibx, cage, limit, util, growth, bump, skew in CASES:
        kva = round((limit or 40.0) * util / 100, 3) if limit else 38.2
        prim = round(kva / 2 * (1 + skew), 3)
        records.append({
            "ibx": ibx, "accountNo": "SAMPLE", "levelType": "cage", "levelValue": cage,
            "isAlarm": "false", "kva": kva, "contractualKva": limit,
            "percentageKva": round(kva / limit, 4) if limit else None,
            "peakKvaLastSevenDays": round(kva * (1 + bump / 100 * (100 / util if util else 1)), 3),
            "primaryKva": prim, "redundantKva": round(kva - prim, 3),
            "readingTime": str(now), "customerName": "SAMPLE DATA",
        })
        if limit:
            pts = []
            for d in range(90, -1, -1):
                v = util - growth / 30 * d + random.gauss(0, 0.8)
                pts.append({"datetime": str(now - d * DAY_MS), "value": f"{v / 100:.4f}"})  # fraction form
            series[f"{ibx}/{cage}"] = pts
    write_json(RAW_CURRENT, {"fetched_at": "SAMPLE", "level": "cage", "records": records, "errors": []})
    write_json(RAW_TRENDING, {"days": 90, "interval": "1d", "series": series, "errors": []})


if __name__ == "__main__":
    main()
