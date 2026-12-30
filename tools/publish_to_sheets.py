"""Step 4 - Deliver: write evaluation + Advisor recommendations to a Google Sheet.

Inputs : .tmp/evaluation.json, .tmp/recommendations.json (optional but expected)
Sheet  : GOOGLE_SHEET_ID in .env. If empty, a new spreadsheet is created and its ID printed -
         paste it into .env so later runs update the same sheet.
Tabs   : Summary, Cage Detail, Recommendations (each rewritten on every run),
         History (one row per cage appended per run - builds your own long-term trend).
Auth   : credentials.json (OAuth desktop client) -> token.json on first run (opens browser).
"""
from __future__ import annotations

import argparse

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from common import EVALUATION, RECOMMENDATIONS, ROOT, env, read_json

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]
TABS = ["Summary", "Cage Detail", "Recommendations", "History"]
DETAIL_COLS = ["status", "ibx", "cage", "label", "kva", "contractual_kva", "utilization_pct",
               "peak_7d_kva", "peak_7d_pct", "headroom_kva", "trend_slope_pct_per_month", "trend_r2",
               "projected_pct_90d", "days_to_warning", "days_to_critical", "days_to_limit",
               "breaker_alarm", "primary_kva", "redundant_kva", "flags"]


def creds() -> Credentials:
    token, secret = ROOT / "token.json", ROOT / "credentials.json"
    c = Credentials.from_authorized_user_file(token, SCOPES) if token.exists() else None
    if c and c.valid:
        return c
    if c and c.expired and c.refresh_token:
        c.refresh(Request())
    else:
        if not secret.exists():
            raise SystemExit("credentials.json missing - see workflow 'Google Sheets setup'")
        c = InstalledAppFlow.from_client_secrets_file(secret, SCOPES).run_local_server(port=0)
    token.write_text(c.to_json())
    token.chmod(0o600)
    return c


def cell(v):
    if v is None:
        return ""
    if isinstance(v, list):
        return "; ".join(map(str, v))
    return v


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sheet-id", default=env("GOOGLE_SHEET_ID"))
    a = ap.parse_args()

    ev = read_json(EVALUATION)
    rec = read_json(RECOMMENDATIONS) if RECOMMENDATIONS.exists() else {}
    meta, rows = ev["meta"], ev["cages"]
    svc = build("sheets", "v4", credentials=creds()).spreadsheets()

    sheet_id = a.sheet_id
    if not sheet_id:
        body = {"properties": {"title": "Equinix Power Draw vs Contract Limit"},
                "sheets": [{"properties": {"title": t}} for t in TABS]}
        sheet_id = svc.create(body=body, fields="spreadsheetId").execute()["spreadsheetId"]
        print(f"Created spreadsheet. Add to .env:  GOOGLE_SHEET_ID={sheet_id}")
    else:
        have = {s["properties"]["title"] for s in svc.get(spreadsheetId=sheet_id).execute()["sheets"]}
        missing = [t for t in TABS if t not in have]
        if missing:
            svc.batchUpdate(spreadsheetId=sheet_id, body={"requests": [
                {"addSheet": {"properties": {"title": t}}} for t in missing]}).execute()

    counts = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    summary = [["Equinix Power Draw vs Contractual Limit"], [],
               ["Data fetched", meta.get("data_fetched_at")], ["Evaluated", meta["evaluated_at"]],
               ["Warning threshold %", meta["warn_pct"]], ["Critical threshold %", meta["crit_pct"]],
               ["Forecast horizon (days)", meta["horizon_days"]], [],
               ["Status", "Cages"], *[[k, v] for k, v in counts.items()], [],
               ["Executive summary"], [rec.get("executive_summary", "(Advisor step not run)")]]
    if meta.get("fetch_errors"):
        summary += [[], ["Fetch errors"], *[[str(e)] for e in meta["fetch_errors"]]]

    detail = [DETAIL_COLS] + [[cell(r.get(c)) for c in DETAIL_COLS] for r in rows]
    recs = [["Priority", "Status", "IBX", "Cage", "Recommendation", "Actions", "Timeline"]] + [
        [x.get("priority"), x.get("status"), x.get("ibx"), x.get("cage"), x.get("recommendation"),
         cell(x.get("actions")), x.get("timeline")] for x in rec.get("sites", [])]

    for tab, values in (("Summary", summary), ("Cage Detail", detail), ("Recommendations", recs)):
        svc.values().clear(spreadsheetId=sheet_id, range=f"'{tab}'").execute()
        svc.values().update(spreadsheetId=sheet_id, range=f"'{tab}'!A1",
                            valueInputOption="RAW", body={"values": values}).execute()

    hist_head = svc.values().get(spreadsheetId=sheet_id, range="'History'!A1:A1").execute()
    hist = [] if hist_head.get("values") else [["evaluated_at", "ibx", "cage", "kva", "contractual_kva",
                                                  "utilization_pct", "peak_7d_pct", "status"]]
    hist += [[meta["evaluated_at"], r["ibx"], r["cage"], cell(r["kva"]), cell(r["contractual_kva"]),
              cell(r.get("utilization_pct")), cell(r.get("peak_7d_pct")), r["status"]] for r in rows]
    svc.values().append(spreadsheetId=sheet_id, range="'History'!A1", valueInputOption="RAW",
                        insertDataOption="INSERT_ROWS", body={"values": hist}).execute()

    print(f"Published: https://docs.google.com/spreadsheets/d/{sheet_id}")


if __name__ == "__main__":
    main()
