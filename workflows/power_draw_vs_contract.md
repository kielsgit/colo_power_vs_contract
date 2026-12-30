# Workflow: Equinix Power Draw vs Contractual Limit

## Objective
For every monitored Equinix cage, compare actual power draw (kVA) with the contractual limit,
forecast which cages will cross thresholds in the foreseeable future, and deliver professional,
prioritised recommendations to a Google Sheet.

## Architecture (three agents, one deliverable)
| Stage | Who | Tool | Output |
|---|---|---|---|
| 0. Inventory | Python | `tools/discover_cages.py` (Power Hierarchy, Lookup fallback) | `.tmp/discovered_cages.csv` → `config/cages.csv` |
| 1. Ingestion | Python | `tools/fetch_current_power.py`, `tools/fetch_trending_power.py` | `.tmp/raw_current.json`, `.tmp/raw_trending.json` |
| 2. Evaluator | Python (deterministic, no LLM math) | `tools/evaluate_power.py` | `.tmp/evaluation.json`, `.tmp/advisor_brief.md` |
| 3. Advisor | Claude (the agent running this workflow) | reads the brief, applies the playbook below | `.tmp/recommendations.json` |
| 4. Deliver | Python | `tools/publish_to_sheets.py` | Google Sheet (Summary, Cage Detail, Recommendations, History) |

Always run tools with the project venv: `.venv/bin/python tools/<name>.py`.

## API specs
The Equinix OpenAPI files under `specs/` are not included in this repository; download them from docs.equinix.com.
- **SmartView v2 (full)**: `specs/smartviewv2_openapi.yaml`. It covers DCIM Power (`/power/v1/current`, `/power/v1/trending`), Power Hierarchy, Power Events, Environment, Assets and Streaming.
- docs.equinix.com returns 403 to automated fetches, so download specs in a browser and save them to `specs/`.
- **Lookup** (cage discovery): `specs/openapilookup.yaml`
- **Reports** (not used yet): `specs/openapireportsv1.yaml`

## Required inputs
- `.env`: `EQUINIX_CLIENT_ID`, `EQUINIX_CLIENT_SECRET`, `EQUINIX_ACCOUNT_NO`, `EQUINIX_IBX` (comma list, for discovery), `GOOGLE_SHEET_ID` (blank on first run)
- Optional `.env`: `WARN_PCT` (80), `CRIT_PCT` (90), `FORECAST_HORIZON_DAYS` (180), `EQUINIX_TOKEN_URL`, `TREND_VALUE_SCALE` (`fraction`|`percent`)
- `config/cages.csv`: cages to monitor (`account_no,ibx,cage_id,label`). Not needed with `--discover`.
- `credentials.json`: Google OAuth desktop client (see setup below).

## Steps
0. **Discover cages** (first run, and whenever cages are added or removed): `discover_cages.py`, then review `.tmp/discovered_cages.csv`. If it looks right, run `discover_cages.py --write-inventory` to replace `config/cages.csv` (the old file is kept as `.bak`).
   - **Default source: SmartView Power Hierarchy**, `GET /smartview/v1/hierarchy/power?accountNo=…[&ibx=…]`. Its cage `levelValue` is exactly what the Power API takes, and it needs no ordering permission. It requires `EQUINIX_ACCOUNT_NO`.
   - **Fallback: Lookup** `GET /colocations/v2/locations?details=true` (`--source lookup` forces it). It is used automatically if the hierarchy fails or finds nothing. Results depend on the user's portal **ordering permission**: the tool tries `WORK_VISIT`, then `CROSS_CONNECT`, then `SHIPMENTS`. Only Lookup reports cage type, and it keeps **PRIVATE** cages unless `--include-shared` is given. With the hierarchy, a shared cage simply shows up later as NO_CONTRACT_DATA.
   - Filters to `EQUINIX_IBX` if set; `--all-accounts` applies to Lookup only.
1. **Fetch current power**
   - Known cage list: `fetch_current_power.py` (reads `config/cages.csv`, GET per cage)
   - All cages on the account: `fetch_current_power.py --discover [--ibx SV1,NY4]` (POST per IBX)
   - Any per-cage failures are recorded in `errors` and do not stop the run. If *every* cage fails, stop and diagnose (usually auth or a wrong account/IBX).
2. **Fetch trend history**: `fetch_trending_power.py --days 90` (daily points; max 365 days). Longer history improves the forecast; use 180 if seasonal load is suspected.
3. **Evaluate**: `evaluate_power.py`. Read `.tmp/advisor_brief.md`.
   - Status uses the **worse of current draw and 7-day peak**, because peaks trip breakers and trigger overage.
   - `CRITICAL` >= 90%, `WARNING` >= 80%, `AT_RISK` = below 80% today but the linear trend reaches 80% within the horizon, `HEALTHY`, `NO_CONTRACT_DATA`.
   - The forecast is a straight-line fit of daily utilisation. Treat `trend_r2 < 0.3` as low confidence and say so.
4. **Advise** (Claude): for each non-HEALTHY cage, write recommendations using the playbook. Use **only** numbers from `evaluation.json`; never recompute or invent figures. Write `.tmp/recommendations.json`:
   ```json
   {
     "executive_summary": "3-5 sentences for management: how many sites at risk, the most urgent, and the headline ask.",
     "sites": [
       {"priority": 1, "status": "CRITICAL", "ibx": "SV1", "cage": "SV1:01:000101",
        "recommendation": "One-paragraph professional assessment citing the figures.",
        "actions": ["Concrete action 1", "Concrete action 2"],
        "timeline": "Immediate (this week)"}
     ]
   }
   ```
   Priority order: CRITICAL, then WARNING with the soonest `days_to_critical`, then AT_RISK by soonest `days_to_warning`, then NO_CONTRACT_DATA.
5. **Publish**: `publish_to_sheets.py`. On the first run it creates the spreadsheet and prints `GOOGLE_SHEET_ID=...`; add that to `.env`.
6. **Report back** to the user: sheet link, status counts, and the top 3 sites in one line each.

## Advisor playbook
Choose actions that fit the cage's numbers and flags. Always state the headroom in kVA and, where a forecast exists, the expected date of the breach.

**CRITICAL (>= 90%, or 7-day peak >= 90%)**
- **Order contractual power increase now.** Open an Equinix order or ticket for additional or upsized power (for example, a larger circuit or an extra primary/redundant pair). Note provisioning lead time (often weeks), so this is the first action.
- **Hardware deployment freeze** in the cage until headroom is restored.
- **Peak shaving:** cap server power through BMC/iDRAC/iLO power-capping policies on non-critical hosts, and stagger batch jobs that create the 7-day peak.
- **Load balance:** check per-circuit and per-phase draw. If the flags show primary/redundant imbalance, a single circuit may hit its breaker limit before the cage does. If the redundant side could not carry the full load in a failover, call that out as a resilience risk.

**WARNING (80-89%)**
- **Ghost / zombie server audit:** decommission powered-on but idle or legacy kit. This commonly reclaims 5-10% of draw.
- **Workload migration:** move non-essential or bursty workloads to another site or the cloud.
- **Consolidation and refresh:** replace older hardware with denser, more efficient platforms.
- **Plan the power increase:** if `days_to_critical` is within the horizon, start the commercial conversation now so capacity lands before the breach date.

**AT_RISK (forecast to reach 80% within the horizon)**
- Add the site to capacity-planning review, and tie the growth rate (%/month) to known projects.
- Require a power budget for every new deployment request.
- Re-check monthly. If confidence is low (r2 < 0.3), recommend watching rather than acting.

**NO_CONTRACT_DATA**
- Confirm whether the space is a private cage with a contractual kVA (`contractualKva` is documented for private cages). If it is shared or cabinet-based, re-run that site at `cabinet` level and compare against `cabinetRating`.

**Do not recommend** changing cooling or temperature setpoints. In Equinix colocation, Equinix controls the facility cooling, and cooling energy is not part of the customer's kVA draw. The only in-scope equivalent is server fan power, which is covered by power capping and hardware refresh.

## Google Sheets setup (one-time)
1. In Google Cloud Console, create or choose a project and enable the **Google Sheets API**.
2. Under APIs & Services, go to Credentials and create an **OAuth client ID** of type **Desktop app**. Download it as `credentials.json` into the project root.
3. On the first `publish_to_sheets.py` run, a browser opens for consent and `token.json` is saved. Both files are gitignored.

## Testing without API access
`make_sample_data.py` writes synthetic data in the API's shape, covering every status. Then run steps 3-5. Its output is marked `SAMPLE`; never publish it as a real report.

## Known quirks / verify on first live run
- **Lookup spec inconsistency:** the cage schema names the field `accountNumbers`, but the response examples use `accountNumber`. `discover_cages.py` accepts both and falls back to the IBX-level `accounts` list. Confirm which field the live API returns.
- **A cage appears once per cabinet** in Lookup responses. The tool de-duplicates by cage id and reports `cabinet_count`.
- **Power Events (`/dcim/v3/powerEvents/*`) are not used yet.** Equinix can raise its own alerts when a cage or cabinet crosses a threshold (for example `CAGE_DRAW` EXCEEDS 80%) and notify by email, SMS or API. Creating an alert configuration changes the live account, so ask the user first. A read-only `powerEvents/search` for ACTIVE events could feed the evaluator's flags.
- **Reports API (`specs/openapireportsv1.yaml`) is not used yet.** It has a `POWER` report category, but report names only come from `GET /v1/reportCenter/reports/definitions` at runtime, and generation is asynchronous (schedule, then poll, then download). It is a candidate fallback if the Power API is unavailable or more than 1 year of history is needed. Run the definitions call once on the live account to see which power reports exist.
- **Auth endpoint:** even the full SmartView v2 spec only says the bearer token is "generated from /v1/auth/satoken endpoint". It never documents that endpoint. The tools default to Equinix's standard OAuth2 client-credentials endpoint `https://api.equinix.com/oauth2/v1/token`. If auth fails, set `EQUINIX_TOKEN_URL` and record the working value here.
- **Business errors arrive as HTTP 200** with `status.type = ERROR` and `statuscode` 3001/3002/3003/4000. The client treats any non-1000 status code as a failure.
- **Trend value scale:** the spec calls the trending value a "%", but its example is `0.147`. The evaluator auto-detects fraction vs percent. On the first live run, compare the latest trend value to the current `utilization_pct` in `evaluation.json`, then pin `TREND_VALUE_SCALE` and note the result here.
- **`percentageKva` from the API** is kept as `api_percentage_kva` for cross-checking only. The evaluator computes its own utilisation from `kva / contractualKva`.
- **Trending window** must be 1 year or less, or the API errors.
- The cage `levelValue` is the **cage unique space id** (for example `SV1:01:000101`), not a display name.

## Change log
- 2026-11-19: Added full SmartView v2 spec. Discovery now uses Power Hierarchy first; Power Events noted as an option. Power endpoints confirmed unchanged.
- 2026-11-18: Added step 0 (Lookup API cage discovery); reviewed Reports API, not adopted yet.
- 2026-11-18: Initial version. Tested end to end on sample data only; not yet run against the live API.
