"""Step 1a - Ingestion: pull current kVA vs contractual kVA for every cage.

Two modes:
  --inventory config/cages.csv   GET /power/v1/current per listed cage (default)
  --discover                     POST /power/v1/current per IBX to get ALL cages on the account
                                 (IBXs come from --ibx or EQUINIX_IBX, comma separated)

Output: .tmp/raw_current.json  -> {"fetched_at":..., "records":[...], "errors":[...]}
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone

from common import CONFIG, RAW_CURRENT, ApiError, EquinixClient, env, write_json


def load_inventory(path) -> list[dict]:
    with open(path, newline="") as f:
        rows = [r for r in csv.DictReader(f) if (r.get("cage_id") or "").strip()
                and not r["ibx"].strip().startswith("#")]
    default_acct = env("EQUINIX_ACCOUNT_NO")
    for r in rows:
        r["account_no"] = (r.get("account_no") or "").strip() or default_acct
        if not r["account_no"]:
            raise SystemExit(f"No account_no for cage {r['cage_id']} and EQUINIX_ACCOUNT_NO unset")
    return rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--inventory", default=str(CONFIG / "cages.csv"))
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--ibx", help="comma-separated IBX codes for --discover")
    ap.add_argument("--level", default="cage", choices=["ibx", "cage", "cabinet", "circuit"])
    a = ap.parse_args()

    client = EquinixClient()
    records, errors = [], []

    if a.discover:
        acct = env("EQUINIX_ACCOUNT_NO", required=True)
        ibxs = [i.strip() for i in (a.ibx or env("EQUINIX_IBX", required=True)).split(",") if i.strip()]
        for ibx in ibxs:
            try:
                data = client.current_all(acct, ibx, a.level)
                items = (data.get("payLoad") or {}).get("data") or []
                records.extend(items)
                print(f"{ibx}: {len(items)} {a.level}(s)")
            except ApiError as e:
                errors.append({"ibx": ibx, "error": str(e)})
                print(f"{ibx}: FAILED {e}")
    else:
        for row in load_inventory(a.inventory):
            key = f"{row['ibx']}/{row['cage_id']}"
            try:
                data = client.current(row["account_no"], row["ibx"], a.level, row["cage_id"])
                rec = data.get("payLoad") or {}
                rec["label"] = row.get("label", "")
                records.append(rec)
                print(f"{key}: {rec.get('kva')} / {rec.get('contractualKva')} kVA")
            except ApiError as e:
                errors.append({"ibx": row["ibx"], "levelValue": row["cage_id"], "error": str(e)})
                print(f"{key}: FAILED {e}")

    write_json(RAW_CURRENT, {"fetched_at": datetime.now(timezone.utc).isoformat(),
                             "level": a.level, "records": records, "errors": errors})
    if not records:
        raise SystemExit("No records fetched - see errors above")


if __name__ == "__main__":
    main()
