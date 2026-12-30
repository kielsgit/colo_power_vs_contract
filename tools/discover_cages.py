"""Step 0 - Inventory: list the account's cages.

Source 1 (default) - SmartView Power Hierarchy (spec: specs/smartviewv2_openapi.yaml)
  GET /smartview/v1/hierarchy/power?accountNo=...[&ibx=...]
  Tree ibx -> cage -> cabinet -> circuit. Its levelValue is exactly what the Power API takes,
  and it does not depend on portal ordering permissions. No PRIVATE/SHARED type.
Source 2 (fallback, or --source lookup) - Lookup API (spec: specs/openapilookup.yaml)
  GET /colocations/v2/locations?permissionCode=...&details=true
  Gives cage type (PRIVATE/SHARED); SHARED skipped unless --include-shared. Depends on the
  user's ordering permission: tries WORK_VISIT, CROSS_CONNECT, SHIPMENTS in turn.

Output: .tmp/discovered_cages.csv always.
        --write-inventory also replaces config/cages.csv (old one kept as cages.csv.bak).
"""
from __future__ import annotations

import argparse
import csv
import shutil

from common import CONFIG, TMP, ApiError, EquinixClient, env

PERMISSION_CODES = ["WORK_VISIT", "CROSS_CONNECT", "SHIPMENTS"]
FIELDS = ["account_no", "ibx", "cage_id", "label", "cage_type", "cabinet_count"]


def parse_hierarchy(nodes: list, account_no: str, ibx: str | None = None) -> list[dict]:
    """Walk the power hierarchy tree and return one row per cage node."""
    rows: dict[str, dict] = {}

    def walk(items, ibx):
        for n in items or []:
            lt = (n.get("levelType") or "").lower()
            node_ibx = n.get("levelValue") if lt == "ibx" else ibx
            if lt == "cage" and n.get("levelValue"):
                kids = n.get("children") or []
                rows.setdefault(n["levelValue"], {
                    "account_no": account_no, "ibx": node_ibx, "cage_id": n["levelValue"],
                    "label": n.get("label") or "", "cage_type": "",
                    "cabinet_count": sum((k.get("levelType") or "").lower() == "cabinet" for k in kids)})
            walk(n.get("children"), node_ibx)

    walk(nodes, ibx)  # if the API returns cages at top level, use the queried IBX
    return sorted(rows.values(), key=lambda r: (r["ibx"] or "", r["cage_id"]))


def parse_locations(data: dict, account_filter: str | None, include_shared: bool) -> list[dict]:
    """Flatten {workVisits|crossConnects|shipments: [ {ibx, accounts, cages:[...]}, ...]}.

    A cage appears once per cabinet in the response, so rows are de-duplicated by cage id.
    """
    cages: dict[str, dict] = {}
    for key, locs in data.items():
        if not isinstance(locs, list):
            continue
        for loc in locs:
            ibx = loc.get("ibx")
            names = {a.get("accountNumber"): a.get("accountName") for a in loc.get("accounts") or []}
            for c in loc.get("cages") or []:
                cid = c.get("id")
                if not cid:
                    continue
                # Spec schema says accountNumbers; spec examples say accountNumber. Accept both,
                # falling back to the IBX-level accounts list.
                raw = c.get("accountNumbers") or c.get("accountNumber") or ""
                accts = [a.strip() for a in str(raw).split(",") if a.strip()] or \
                        [a for a in names if a]
                if account_filter and account_filter not in accts:
                    continue
                ctype = (c.get("type") or "PRIVATE").upper()
                if ctype == "SHARED" and not include_shared:
                    continue
                row = cages.setdefault(cid, {
                    "account_no": account_filter or (accts[0] if accts else ""),
                    "ibx": ibx, "cage_id": cid,
                    "label": names.get(account_filter or (accts[0] if accts else ""), "") or "",
                    "cage_type": ctype, "cabinets": set()})
                if c.get("cabinetId"):
                    row["cabinets"].add(c["cabinetId"])
    out = []
    for r in sorted(cages.values(), key=lambda r: (r["ibx"] or "", r["cage_id"])):
        r["cabinet_count"] = len(r.pop("cabinets"))
        out.append(r)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", choices=["auto", "hierarchy", "lookup"], default="auto",
                    help="auto = hierarchy, falling back to lookup if it fails or finds nothing")
    ap.add_argument("--ibx", help="comma-separated IBX filter (default: EQUINIX_IBX, else all)")
    ap.add_argument("--permission", choices=PERMISSION_CODES, help="lookup only: force one permission code")
    ap.add_argument("--all-accounts", action="store_true", help="ignore EQUINIX_ACCOUNT_NO filter")
    ap.add_argument("--include-shared", action="store_true")
    ap.add_argument("--write-inventory", action="store_true", help="replace config/cages.csv")
    a = ap.parse_args()

    ibx_arg = a.ibx or env("EQUINIX_IBX")
    ibxs = [i.strip() for i in ibx_arg.split(",") if i.strip()] if ibx_arg else None
    acct = None if a.all_accounts else env("EQUINIX_ACCOUNT_NO")
    client = EquinixClient()

    rows, used = [], None
    if a.source in ("auto", "hierarchy"):
        if not acct:
            print("hierarchy: skipped - needs EQUINIX_ACCOUNT_NO (not --all-accounts)")
        else:
            try:
                for ibx in ibxs or [None]:
                    rows += parse_hierarchy(client.power_hierarchy(acct, ibx), acct, ibx)
                print(f"hierarchy: {len(rows)} cage(s)")
                used = "power hierarchy" if rows else None
            except ApiError as e:
                print(f"hierarchy: {e}")
        if a.source == "hierarchy" and not rows:
            raise SystemExit("No cages found in the power hierarchy.")

    for code in ([] if rows else [a.permission] if a.permission else PERMISSION_CODES):
        try:
            rows = parse_locations(client.locations(code, ibxs), acct, a.include_shared)
        except ApiError as e:
            print(f"{code}: {e}")
            continue
        print(f"{code}: {len(rows)} cage(s)")
        if rows:
            used = code
            break
    if not rows:
        raise SystemExit("No cages found. Check account number, IBX filter and the user's portal permissions.")

    out = TMP / "discovered_cages.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print(f"wrote .tmp/{out.name} ({len(rows)} cages via {used})")
    for r in rows:
        print(f"  {r['ibx']:<5} {r['cage_id']:<22} {r['cage_type']:<8} acct={r['account_no']} cabinets={r['cabinet_count']}")

    if a.write_inventory:
        inv = CONFIG / "cages.csv"
        if inv.exists():
            shutil.copy(inv, inv.with_suffix(".csv.bak"))
        shutil.copy(out, inv)
        print("replaced config/cages.csv (backup: config/cages.csv.bak)")


if __name__ == "__main__":
    main()
