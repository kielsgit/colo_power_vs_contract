"""The evaluator decides every status and forecast, so its rules are pinned here."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from evaluate_power import DAY_MS, evaluate, forecast, trend_to_percent  # noqa: E402


def rec(kva, limit, peak=None, **extra):
    return {"ibx": "XX1", "levelValue": "XX1:01:000001", "kva": kva, "contractualKva": limit,
            "peakKvaLastSevenDays": peak if peak is not None else kva, **extra}


def daily(start_pct, per_day, days=60, scale=100):
    return [{"datetime": str(d * DAY_MS), "value": str((start_pct + per_day * d) / scale)} for d in range(days)]


def status(r, series=()):
    return evaluate(r, list(series), 80, 90, 180)["status"]


def test_status_thresholds():
    assert status(rec(79.9, 100)) == "HEALTHY"
    assert status(rec(80, 100)) == "WARNING"
    assert status(rec(90, 100)) == "CRITICAL"


def test_peak_counts_when_it_is_worse_than_the_current_draw():
    row = evaluate(rec(70, 100, peak=92), [], 80, 90, 180)
    assert row["status"] == "CRITICAL"
    assert row["headroom_kva"] == 8


def test_missing_contract_limit_is_reported_not_guessed():
    assert status(rec(38.2, None)) == "NO_CONTRACT_DATA"
    assert status(rec(38.2, 0)) == "NO_CONTRACT_DATA"


def test_growth_puts_a_healthy_cage_at_risk():
    series = daily(60, 0.1)  # 65.9% today, 80% in about 141 days
    row = evaluate(rec(65.9, 100), series, 80, 90, 180)
    assert row["status"] == "AT_RISK"
    assert 139 <= row["days_to_warning"] <= 142


def test_flat_or_falling_load_never_breaches():
    row = evaluate(rec(54, 100), daily(60, -0.1), 80, 90, 180)
    assert row["status"] == "HEALTHY"
    assert row["days_to_warning"] is None


def test_short_history_gives_no_forecast():
    assert "note" in forecast([(d, 50.0) for d in range(5)], {"warning": 80})


def test_trend_values_as_fraction_or_percent():
    as_fraction, scale = trend_to_percent(daily(60, 0), 60)
    assert scale == "fraction(x100)" and round(as_fraction[0][1]) == 60
    as_percent, scale = trend_to_percent(daily(60, 0, scale=1), 60)
    assert scale == "percent" and round(as_percent[0][1]) == 60


def test_imbalanced_feeds_are_flagged():
    row = evaluate(rec(50, 100, primaryKva=35, redundantKva=15), [], 80, 90, 180)
    assert any("imbalanced" in f for f in row["flags"])
