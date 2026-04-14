"""Oracle helpers for Nightscout report logic.

Includes:
- Glucose distribution metrics mirroring
  `lib/report_plugins/glucosedistribution.js`
- Treatment insulin/carb aggregation semantics aligned with Nightscout
  report data preparation (`lib/report/reportclient.js` + report plugins)
"""

from __future__ import annotations

from datetime import datetime
import math
from statistics import mean, median, pstdev


def _parse_entry(entry: dict) -> tuple[datetime, int, float] | None:
    if "sgv" not in entry or "dateString" not in entry:
        return None
    try:
        ts = datetime.fromisoformat(entry["dateString"].replace("Z", "+00:00"))
    except ValueError:
        return None
    sgv = entry["sgv"]
    bg_value = entry.get("bgValue", sgv)
    return ts, sgv, bg_value


def _floor_one_decimal(value: float) -> float:
    return int(value * 10) / 10


def _round_one_decimal(value: float) -> float:
    return round(value, 1)


def compute_glucose_distribution_oracle(
    entries: list[dict],
    target_low: int = 70,
    target_high: int = 180,
) -> dict:
    """Compute report-like metrics following Nightscout distribution logic."""
    parsed = [p for p in (_parse_entry(e) for e in entries) if p is not None]
    if not parsed:
        return {
            "ranges": {
                "low": {"pct": 0.0, "count": 0},
                "normal": {"pct": 0.0, "count": 0},
                "high": {"pct": 0.0, "count": 0},
            },
            "overall": {
                "count": 0,
                "mean": 0.0,
                "median": 0.0,
                "stddev": 0.0,
                "estimated_hba1c_dcct": 0.0,
                "estimated_hba1c_ifcc": 0,
            },
        }

    parsed.sort(key=lambda x: x[0])
    total = len(parsed)

    low_vals = sorted([sgv for _, sgv, _ in parsed if 0 < sgv < target_low])
    normal_vals = sorted(
        [sgv for _, sgv, _ in parsed if target_low <= sgv < target_high]
    )
    high_vals = sorted([sgv for _, sgv, _ in parsed if sgv >= target_high])

    def range_stats(values: list[int]) -> dict:
        count = len(values)
        pct = _round_one_decimal((100 * count) / total)
        if count == 0:
            return {
                "pct": pct,
                "count": 0,
                "mean": None,
                "median": None,
                "stddev": None,
            }
        midpoint = count // 2
        return {
            "pct": pct,
            "count": count,
            "mean": _floor_one_decimal(mean(values)),
            "median": float(values[midpoint]),
            "stddev": _floor_one_decimal(pstdev(values)),
        }

    low = range_stats(low_vals)
    high = range_stats(high_vals)
    normal = range_stats(normal_vals)

    # Nightscout enforces exact 100% by recomputing normal from low/high.
    normal["pct"] = _round_one_decimal(100 - low["pct"] - high["pct"])

    all_sgv = [sgv for _, sgv, _ in parsed]
    all_bg_mgdl = [bg for _, _, bg in parsed]
    avg = mean(all_sgv)
    avg_mgdl = mean(all_bg_mgdl)

    estimated_dcct = _round_one_decimal((avg_mgdl + 46.7) / 28.7)
    estimated_ifcc = round((((avg_mgdl + 46.7) / 28.7) - 2.15) * 10.929)

    return {
        "ranges": {"low": low, "normal": normal, "high": high},
        "overall": {
            "count": total,
            "mean": _round_one_decimal(avg),
            "median": _round_one_decimal(float(median(all_sgv))),
            "stddev": _round_one_decimal(pstdev(all_sgv)),
            "estimated_hba1c_dcct": estimated_dcct,
            "estimated_hba1c_ifcc": estimated_ifcc,
        },
    }


def _parse_timestamp_for_treatment(treatment: dict) -> datetime | None:
    raw = treatment.get("created_at") or treatment.get("timestamp")
    if not raw or not isinstance(raw, str):
        return None
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None


def _safe_float(value: object) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed) or math.isinf(parsed):
        return None
    return parsed


def compute_treatment_distribution_oracle(treatments: list[dict]) -> dict:
    """Compute treatment metrics mirroring Nightscout report semantics.

    Mirrors report behavior where carbs and insulin sums are collected from
    truthy treatment fields (with numeric parsing).
    """
    by_day: dict[str, dict] = {}
    for treatment in treatments:
        ts = _parse_timestamp_for_treatment(treatment)
        if ts is None:
            continue

        day_key = ts.strftime("%Y-%m-%d")
        day = by_day.setdefault(
            day_key,
            {
                "date": day_key,
                "total_bolus_units": 0.0,
                "total_carbs_g": 0.0,
                "bolus_count": 0,
                "meal_count": 0,
                "treatments_count": 0,
            },
        )
        day["treatments_count"] += 1

        insulin = _safe_float(treatment.get("insulin"))
        relative = _safe_float(treatment.get("relative"))
        carbs = _safe_float(treatment.get("carbs"))

        bolus_units = 0.0
        if insulin not in (None, 0.0):
            bolus_units += insulin
        if relative not in (None, 0.0):
            bolus_units += relative

        if bolus_units != 0.0:
            day["total_bolus_units"] += bolus_units
            day["bolus_count"] += 1

        if carbs not in (None, 0.0):
            day["total_carbs_g"] += carbs
            day["meal_count"] += 1

    days = []
    total_bolus_units = 0.0
    total_carbs = 0.0
    total_bolus_events = 0
    total_meal_events = 0
    total_treatments = 0

    for day_key in sorted(by_day.keys()):
        day = by_day[day_key]
        total_bolus_units += day["total_bolus_units"]
        total_carbs += day["total_carbs_g"]
        total_bolus_events += day["bolus_count"]
        total_meal_events += day["meal_count"]
        total_treatments += day["treatments_count"]

        avg_carbs_per_meal = 0.0
        if day["meal_count"] > 0:
            avg_carbs_per_meal = day["total_carbs_g"] / day["meal_count"]

        days.append(
            {
                "date": day["date"],
                "total_bolus_units": round(day["total_bolus_units"], 1),
                "total_carbs_g": round(day["total_carbs_g"], 1),
                "bolus_count": day["bolus_count"],
                "meal_count": day["meal_count"],
                "avg_carbs_per_meal": round(avg_carbs_per_meal, 1),
                "treatments_count": day["treatments_count"],
            }
        )

    weekday_names = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    weekday_buckets: dict[str, dict[str, list[float]]] = {}
    for day in days:
        day_ts = datetime.fromisoformat(f"{day['date']}T00:00:00+00:00")
        weekday = weekday_names[day_ts.weekday()]
        bucket = weekday_buckets.setdefault(
            weekday, {"bolus": [], "carbs": []}
        )
        bucket["bolus"].append(day["total_bolus_units"])
        bucket["carbs"].append(day["total_carbs_g"])

    weekday_avgs = {
        weekday: {
            "avg_daily_bolus_units": round(
                mean(values["bolus"]), 1
            ),
            "avg_daily_carbs_g": round(mean(values["carbs"]), 1),
        }
        for weekday, values in weekday_buckets.items()
    }

    avg_daily_bolus_units = 0.0
    avg_daily_carbs_g = 0.0
    if days:
        avg_daily_bolus_units = total_bolus_units / len(days)
        avg_daily_carbs_g = total_carbs / len(days)

    avg_carbs_per_meal = 0.0
    if total_meal_events > 0:
        avg_carbs_per_meal = total_carbs / total_meal_events

    return {
        "total_treatments": total_treatments,
        "days": days,
        "summary": {
            "days_with_treatments": len(days),
            "total_bolus_units": round(total_bolus_units, 1),
            "total_carbs_g": round(total_carbs, 1),
            "total_bolus_events": total_bolus_events,
            "total_meal_events": total_meal_events,
            "avg_daily_bolus_units": round(avg_daily_bolus_units, 1),
            "avg_daily_carbs_g": round(avg_daily_carbs_g, 1),
            "avg_carbs_per_meal": round(avg_carbs_per_meal, 1),
            "weekday_avgs": weekday_avgs,
        },
    }


