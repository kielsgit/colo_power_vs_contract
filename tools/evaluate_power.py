"""Step 2 - Evaluator: deterministic utilization math, risk status, and linear forecast.

No LLM math. Everything the Advisor sees is computed here.

Inputs : .tmp/raw_current.json, .tmp/raw_trending.json (optional)
Outputs: .tmp/evaluation.json   (all cages, machine-readable)
         .tmp/advisor_brief.md  (flagged cages, handed to the Advisor step)

Thresholds (override in .env): WARN_PCT=80  CRIT_PCT=90  FORECAST_HORIZON_DAYS=180
Status is judged on the WORSE of current draw and 7-day peak - peaks trip breakers.
"""
from __future__ import annotations

import statistics
from datetime import datetime, timezone

from common import ADVISOR_BRIEF, EVALUATION, RAW_CURRENT, RAW_TRENDING, env, read_json, write_json

DAY_MS = 86_400_000
MIN_TREND_POINTS = 14
MAX_FORECAST_DAYS = 1095  # beyond ~3 years a straight-line projection is meaningless
STATUS_ORDER = ["CRITICAL", "WARNING", "AT_RISK", "HEALTHY", "NO_CONTRACT_DATA"]


def num(v):
    try:
        f = float(v)
        return f if f == f else None  # drop NaN
    except (TypeError, ValueError):
        return None


def pct(a, b):
    return round(a / b * 100, 2) if a is not None and b else None


def trend_to_percent(points: list[dict], current_pct: float | None) -> tuple[list[tuple[float, float]], str]:
    """Return [(day_offset, pct)] plus the scale detected.

    The spec calls the value 'draw kVA to max allowed (%)' but the example is '0.147', so it may
    be a fraction. If values look like fractions while current utilization is clearly a percent,
    scale x100. VERIFY on first live run and pin TREND_VALUE_SCALE in .env if needed.
    """
    pts = [(num(p.get("datetime")), num(p.get("value"))) for p in points]
    pts = sorted((t, v) for t, v in pts if t is not None and v is not None)
    if not pts:
        return [], "none"
    forced = env("TREND_VALUE_SCALE")  # "fraction" | "percent"
    med = statistics.median(v for _, v in pts)
    if forced == "fraction" or (forced != "percent" and med <= 1.5 and (current_pct or 0) > 5):
        pts, scale = [(t, v * 100) for t, v in pts], "fraction(x100)"
    else:
        scale = "percent"
    t0 = pts[-1][0]
    return [((t - t0) / DAY_MS, v) for t, v in pts], scale


def forecast(series, thresholds: dict[str, float]) -> dict:
    if len(series) < MIN_TREND_POINTS:
        return {"trend_points": len(series), "note": "insufficient history for forecast"}
    xs, ys = zip(*series)
    slope, intercept = statistics.linear_regression(xs, ys)  # intercept = fitted value today
    r2 = statistics.correlation(xs, ys) ** 2 if len(set(ys)) > 1 else 0.0
    out = {
        "trend_points": len(series),
        "trend_slope_pct_per_month": round(slope * 30, 2),
        "trend_r2": round(r2, 2),
        "fitted_pct_today": round(intercept, 2),
        "projected_pct_90d": round(intercept + slope * 90, 2),
    }
    for name, thr in thresholds.items():
        if intercept >= thr:
            out[f"days_to_{name}"] = 0
        elif slope > 0 and (thr - intercept) / slope <= MAX_FORECAST_DAYS:
            out[f"days_to_{name}"] = int((thr - intercept) / slope)
        else:
            out[f"days_to_{name}"] = None  # flat/declining: not reached
    return out


def evaluate(rec: dict, series: list[dict], warn: float, crit: float, horizon: int) -> dict:
    kva = num(rec.get("kva"))
    limit = num(rec.get("contractualKva"))
    peak = num(rec.get("peakKvaLastSevenDays"))
    row = {
        "ibx": rec.get("ibx"), "cage": rec.get("levelValue"), "label": rec.get("label", ""),
        "customer": rec.get("customerName"),
        "kva": kva, "contractual_kva": limit,
        "utilization_pct": pct(kva, limit),
        "api_percentage_kva": num(rec.get("percentageKva")),
        "peak_7d_kva": peak, "peak_7d_pct": pct(peak, limit),
        "primary_kva": num(rec.get("primaryKva")), "redundant_kva": num(rec.get("redundantKva")),
        "breaker_alarm": str(rec.get("isAlarm")).lower() == "true",
        "headroom_kva": round(limit - max(kva or 0, peak or 0), 3) if limit else None,
        "reading_time": rec.get("readingTime"),
        "flags": [],
    }
    if not limit:
        row["status"] = "NO_CONTRACT_DATA"
        row["flags"].append("contractualKva missing or zero - check this is a private cage")
        return row

    basis = max(v for v in (row["utilization_pct"], row["peak_7d_pct"], 0) if v is not None)
    row["basis_pct"] = basis
    pts, scale = trend_to_percent(series, row["utilization_pct"])
    row["trend_scale"] = scale
    row.update(forecast(pts, {"warning": warn, "critical": crit, "limit": 100.0}))

    if basis >= crit:
        row["status"] = "CRITICAL"
    elif basis >= warn:
        row["status"] = "WARNING"
    elif row.get("days_to_warning") is not None and row["days_to_warning"] <= horizon:
        row["status"] = "AT_RISK"
    else:
        row["status"] = "HEALTHY"

    if row["status"] == "WARNING" and (row.get("days_to_critical") or 10**9) <= horizon:
        row["flags"].append(f"forecast to reach CRITICAL in ~{row['days_to_critical']} days")
    if (row.get("days_to_limit") or 10**9) <= horizon:
        row["flags"].append(f"forecast to reach 100% of contract in ~{row['days_to_limit']} days")
    if row["breaker_alarm"]:
        row["flags"].append("breaker-trip alarm active")
    if row["peak_7d_pct"] and row["utilization_pct"] and row["peak_7d_pct"] - row["utilization_pct"] >= 10:
        row["flags"].append("7-day peak is 10+ pts above current draw (spiky load)")
    p, r = row["primary_kva"], row["redundant_kva"]
    if p and r and abs(p - r) / max(p, r) > 0.2:
        row["flags"].append("primary/redundant draw imbalanced >20%")
    if row.get("trend_r2") is not None and row.get("trend_r2") < 0.3 and row.get("trend_slope_pct_per_month", 0) > 0:
        row["flags"].append("forecast low-confidence (noisy trend, r2<0.3)")
    return row


def brief(rows: list[dict], meta: dict) -> str:
    flagged = [r for r in rows if r["status"] in ("CRITICAL", "WARNING", "AT_RISK", "NO_CONTRACT_DATA")]
    counts = {s: sum(r["status"] == s for r in rows) for s in STATUS_ORDER}
    lines = [
        "# Advisor brief - power draw vs contractual limit", "",
        f"Evaluated {meta['evaluated_at']} | thresholds: warning {meta['warn_pct']}%, "
        f"critical {meta['crit_pct']}%, forecast horizon {meta['horizon_days']} days", "",
        "Counts: " + ", ".join(f"{k} {v}" for k, v in counts.items()), "",
    ]
    if not flagged:
        lines.append("All cages are within safe thresholds with no forecast breach. No action required.")
        return "\n".join(lines)
    lines += ["| Status | IBX | Cage | Draw kVA | Limit kVA | Util % | 7d peak % | Headroom kVA | Trend %/mo | Days to warn / crit / 100% | Flags |",
              "|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in flagged:
        d = " / ".join("-" if r.get(k) is None else str(r[k]) for k in ("days_to_warning", "days_to_critical", "days_to_limit"))
        lines.append(f"| {r['status']} | {r['ibx']} | {r['cage']} | {r['kva']} | {r['contractual_kva']} | "
                     f"{r.get('utilization_pct')} | {r.get('peak_7d_pct')} | {r.get('headroom_kva')} | "
                     f"{r.get('trend_slope_pct_per_month', '-')} | {d} | {'; '.join(r['flags']) or '-'} |")
    return "\n".join(lines)


def main() -> None:
    warn = float(env("WARN_PCT", "80"))
    crit = float(env("CRIT_PCT", "90"))
    horizon = int(env("FORECAST_HORIZON_DAYS", "180"))
    current = read_json(RAW_CURRENT)
    trending = read_json(RAW_TRENDING)["series"] if RAW_TRENDING.exists() else {}

    rows = [evaluate(rec, trending.get(f"{rec.get('ibx')}/{rec.get('levelValue')}", []), warn, crit, horizon)
            for rec in current["records"]]
    rows.sort(key=lambda r: (STATUS_ORDER.index(r["status"]), -(r.get("basis_pct") or 0)))
    meta = {"evaluated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "data_fetched_at": current.get("fetched_at"), "warn_pct": warn, "crit_pct": crit,
            "horizon_days": horizon, "fetch_errors": current.get("errors", [])}
    write_json(EVALUATION, {"meta": meta, "cages": rows})
    ADVISOR_BRIEF.write_text(brief(rows, meta))
    print(f"wrote .tmp/{ADVISOR_BRIEF.name}")
    for r in rows:
        print(f"  {r['status']:<17} {r['ibx']}/{r['cage']}  util={r.get('utilization_pct')}%  "
              f"peak7d={r.get('peak_7d_pct')}%  days_to_crit={r.get('days_to_critical', '-')}")


if __name__ == "__main__":
    main()
