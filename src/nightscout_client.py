import os
from datetime import datetime, timedelta, timezone
import math
from typing import Optional

import httpx

NIGHTSCOUT_URL = os.environ.get("NIGHTSCOUT_URL", "")
NIGHTSCOUT_API_SECRET = os.environ.get("NIGHTSCOUT_API_SECRET", "")
NIGHTSCOUT_TOKEN = os.environ.get("NIGHTSCOUT_TOKEN", "")
REQUEST_TIMEOUT = int(os.environ.get("NIGHTSCOUT_TIMEOUT", "30"))


def _headers() -> dict:
    """Build auth headers for Nightscout API."""
    h: dict = {"Content-Type": "application/json", "Accept": "application/json"}
    if NIGHTSCOUT_API_SECRET:
        h["api-secret"] = NIGHTSCOUT_API_SECRET
    return h


def _params() -> dict:
    """Build query params with token if set."""
    if NIGHTSCOUT_TOKEN:
        return {"token": NIGHTSCOUT_TOKEN}
    return {}


def _url(path: str) -> str:
    base = NIGHTSCOUT_URL.rstrip("/")
    return f"{base}/api/v1/{path.lstrip('/')}"


def _get(path: str, params: Optional[dict] = None) -> any:
    p = {**_params(), **(params or {})}
    resp = httpx.get(_url(path), headers=_headers(), params=p, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    return resp.json()


def _post(path: str, data: any) -> any:
    resp = httpx.post(
        _url(path), headers=_headers(), params=_params(),
        json=data, timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def _put(path: str, data: any) -> any:
    resp = httpx.put(
        _url(path), headers=_headers(), params=_params(),
        json=data, timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def _delete(path: str) -> any:
    resp = httpx.delete(
        _url(path), headers=_headers(), params=_params(),
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json() if resp.text else {"ok": True}


# ---------------------------------------------------------------------------
# Health
# ---------------------------------------------------------------------------

def health_check() -> bool:
    try:
        resp = httpx.get(
            f"{NIGHTSCOUT_URL.rstrip('/')}/api/v1/status.json",
            headers=_headers(), params=_params(), timeout=5,
        )
        return resp.status_code == 200
    except httpx.HTTPError:
        return False


# ---------------------------------------------------------------------------
# Server status / settings
# ---------------------------------------------------------------------------

def get_server_status() -> dict:
    return _get("status.json")


# ---------------------------------------------------------------------------
# Entries (CGM readings)
# ---------------------------------------------------------------------------

def get_entries(count: int = 10, find: Optional[dict] = None) -> list:
    params = {"count": str(count)}
    if find:
        for k, v in find.items():
            params[f"find[{k}]"] = str(v)
    return _get("entries.json", params)


def get_entries_by_range(date_from: str, date_to: str, count: int = 1000) -> list:
    params = {
        "find[dateString][$gte]": date_from,
        "find[dateString][$lte]": date_to,
        "count": str(count),
    }
    return _get("entries.json", params)


# ---------------------------------------------------------------------------
# Treatments (insulin, carbs, temp basals, notes)
# ---------------------------------------------------------------------------

def get_treatments(count: int = 10, find: Optional[dict] = None) -> list:
    params = {"count": str(count)}
    if find:
        for k, v in find.items():
            params[f"find[{k}]"] = str(v)
    return _get("treatments.json", params)


def get_treatments_by_range(date_from: str, date_to: str, count: int = 1000) -> list:
    params = {
        "find[created_at][$gte]": date_from,
        "find[created_at][$lte]": date_to,
        "count": str(count),
    }
    return _get("treatments.json", params)


def add_treatment(treatment: dict) -> any:
    return _post("treatments", [treatment])


def delete_treatment(treatment_id: str) -> any:
    return _delete(f"treatments/{treatment_id}")


# ---------------------------------------------------------------------------
# Profile
# ---------------------------------------------------------------------------

def get_profiles() -> list:
    return _get("profile.json")


def update_profile(profile: dict) -> any:
    return _put("profile", profile)


# ---------------------------------------------------------------------------
# Device status (pump, loop, uploader)
# ---------------------------------------------------------------------------

def get_device_status(count: int = 1) -> list:
    return _get("devicestatus.json", {"count": str(count)})


# ---------------------------------------------------------------------------
# Aggregated statistics (batch queries)
# ---------------------------------------------------------------------------


def _parse_iso_timestamp(value: any) -> Optional[datetime]:
    if not value or not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


def _parse_number(value: any) -> Optional[float]:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(parsed) or math.isinf(parsed):
        return None
    return parsed


def _round_one_decimal(value: float) -> float:
    return round(value, 1)


def get_aggregated_treatment_stats(
    date_from: str,
    date_to: str,
    time_start: Optional[str] = None,
    time_end: Optional[str] = None,
    days_of_week: Optional[list[int]] = None,
) -> dict:
    """Fetch all treatments for a date range and aggregate insulin/carbs.
    Supports optional filtering by time window and days of week.

    Args:
        date_from: Start date in ISO format (e.g. '2026-01-03T00:00:00Z')
        date_to: End date in ISO format (e.g. '2026-04-03T23:59:59Z')
        time_start: Optional start time filter (e.g. '08:00')
        time_end: Optional end time filter (e.g. '10:00')
        days_of_week: Optional list of weekday indices (0=Mon, 6=Sun)

    Returns:
        dict with 'days' (list of daily treatment stats) and 'summary'
    """
    treatments = get_treatments_by_range(date_from, date_to, count=999999)

    if not treatments:
        return {
            "period_from": date_from,
            "period_to": date_to,
            "total_treatments": 0,
            "days": [],
            "summary": {
                "days_with_treatments": 0,
                "total_bolus_units": 0.0,
                "total_carbs_g": 0.0,
                "total_bolus_events": 0,
                "total_meal_events": 0,
                "avg_daily_bolus_units": 0.0,
                "avg_daily_carbs_g": 0.0,
                "avg_carbs_per_meal": 0.0,
                "weekday_avgs": {},
            },
        }

    by_day: dict[str, dict] = {}
    total_included_treatments = 0

    for treatment in treatments:
        ts = _parse_iso_timestamp(treatment.get("created_at"))
        if ts is None:
            ts = _parse_iso_timestamp(treatment.get("timestamp"))
        if ts is None:
            continue

        # Filter by days of week
        if days_of_week is not None and ts.weekday() not in days_of_week:
            continue

        # Filter by time window
        if time_start or time_end:
            treatment_time = ts.strftime("%H:%M")
            if time_start and treatment_time < time_start:
                continue
            if time_end and treatment_time > time_end:
                continue

        total_included_treatments += 1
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

        insulin = _parse_number(treatment.get("insulin"))
        relative = _parse_number(treatment.get("relative"))
        carbs = _parse_number(treatment.get("carbs"))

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

    daily_stats: list[dict] = []
    total_bolus_units = 0.0
    total_carbs = 0.0
    total_bolus_events = 0
    total_meal_events = 0

    for day_key in sorted(by_day.keys()):
        day = by_day[day_key]
        total_bolus_units += day["total_bolus_units"]
        total_carbs += day["total_carbs_g"]
        total_bolus_events += day["bolus_count"]
        total_meal_events += day["meal_count"]

        avg_carbs_per_meal = 0.0
        if day["meal_count"] > 0:
            avg_carbs_per_meal = day["total_carbs_g"] / day["meal_count"]

        daily_stats.append(
            {
                "date": day["date"],
                "total_bolus_units": _round_one_decimal(
                    day["total_bolus_units"]
                ),
                "total_carbs_g": _round_one_decimal(day["total_carbs_g"]),
                "bolus_count": day["bolus_count"],
                "meal_count": day["meal_count"],
                "avg_carbs_per_meal": _round_one_decimal(avg_carbs_per_meal),
                "treatments_count": day["treatments_count"],
            }
        )

    days_with_treatments = len(daily_stats)
    avg_daily_bolus = 0.0
    avg_daily_carbs = 0.0
    if days_with_treatments > 0:
        avg_daily_bolus = total_bolus_units / days_with_treatments
        avg_daily_carbs = total_carbs / days_with_treatments

    avg_carbs_per_meal = 0.0
    if total_meal_events > 0:
        avg_carbs_per_meal = total_carbs / total_meal_events

    weekday_names = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    ]
    weekday_stats: dict[str, dict] = {}
    for day in daily_stats:
        day_ts = datetime.fromisoformat(f"{day['date']}T00:00:00+00:00")
        weekday = weekday_names[day_ts.weekday()]
        bucket = weekday_stats.setdefault(
            weekday,
            {"bolus": [], "carbs": []},
        )
        bucket["bolus"].append(day["total_bolus_units"])
        bucket["carbs"].append(day["total_carbs_g"])

    weekday_avgs: dict[str, dict] = {}
    for weekday, values in weekday_stats.items():
        weekday_avgs[weekday] = {
            "avg_daily_bolus_units": _round_one_decimal(
                sum(values["bolus"]) / len(values["bolus"])
            ),
            "avg_daily_carbs_g": _round_one_decimal(
                sum(values["carbs"]) / len(values["carbs"])
            ),
        }

    return {
        "period_from": date_from,
        "period_to": date_to,
        "total_treatments": total_included_treatments,
        "days": daily_stats,
        "filters": {
            "time_start": time_start,
            "time_end": time_end,
            "days_of_week": days_of_week,
        },
        "summary": {
            "days_with_treatments": days_with_treatments,
            "total_bolus_units": _round_one_decimal(total_bolus_units),
            "total_carbs_g": _round_one_decimal(total_carbs),
            "total_bolus_events": total_bolus_events,
            "total_meal_events": total_meal_events,
            "avg_daily_bolus_units": _round_one_decimal(avg_daily_bolus),
            "avg_daily_carbs_g": _round_one_decimal(avg_daily_carbs),
            "avg_carbs_per_meal": _round_one_decimal(avg_carbs_per_meal),
            "weekday_avgs": weekday_avgs,
        },
    }

def get_aggregated_glucose_stats(date_from: str, date_to: str) -> dict:
    """Fetch all glucose readings for a date range in ONE API call
    and aggregate by day. Returns daily stats and weekly/overall
    summaries.

    Args:
        date_from: Start date in ISO format
            (e.g. '2026-01-03T00:00:00Z')
        date_to: End date in ISO format
            (e.g. '2026-04-03T23:59:59Z')

    Returns:
        dict with 'days' (list of daily stats) and 'summary'
    """
    # Single API call for entire range
    readings = get_entries_by_range(
        date_from, date_to, count=999999
    )

    if not readings:
        return {
            "period_from": date_from,
            "period_to": date_to,
            "days": [],
            "summary": {}
        }

    # Group readings by day
    by_day: dict[str, list] = {}
    for entry in readings:
        if "sgv" not in entry or "dateString" not in entry:
            continue
        try:
            ts = datetime.fromisoformat(
                entry["dateString"].replace("Z", "+00:00")
            )
            day_key = ts.strftime("%Y-%m-%d")
            by_day.setdefault(day_key, []).append(entry["sgv"])
        except (ValueError, KeyError):
            pass

    # Compute daily stats
    daily_stats = []
    all_readings = []
    for day_key in sorted(by_day.keys()):
        values = by_day[day_key]
        all_readings.extend(values)
        avg = sum(values) / len(values)
        below_70 = sum(1 for v in values if v < 70)
        above_180 = sum(1 for v in values if v >= 180)
        in_range = len(values) - below_70 - above_180
        in_tight_range = sum(1 for v in values if 70 <= v <= 140)
        sorted_vals = sorted(values)
        median = sorted_vals[len(values) // 2]
        std_dev = (
            sum((v - avg) ** 2 for v in values) / len(values)
        ) ** 0.5

        daily_stats.append({
            "date": day_key,
            "avg": round(avg, 1),
            "median": median,
            "std_dev": round(std_dev, 1),
            "min": min(values),
            "max": max(values),
            "readings": len(values),
            "tir_pct": round(in_range / len(values) * 100, 1),
            "titr_pct": round(
                in_tight_range / len(values) * 100, 1
            ),
            "tir_low_pct": round(below_70 / len(values) * 100, 1),
            "tir_high_pct": round(
                above_180 / len(values) * 100, 1
            ),
        })

    # Compute overall summary
    overall_avg = (
        sum(all_readings) / len(all_readings) if all_readings else 0
    )
    overall_below_70 = sum(1 for v in all_readings if v < 70)
    overall_above_180 = sum(1 for v in all_readings if v >= 180)
    overall_in_range = (
        len(all_readings) - overall_below_70 - overall_above_180
    )
    overall_in_tight_range = sum(
        1 for v in all_readings if 70 <= v <= 140
    )
    overall_std_dev = (
        (
            sum((v - overall_avg) ** 2 for v in all_readings)
            / len(all_readings)
        ) ** 0.5
        if all_readings
        else 0
    )
    estimated_hba1c = (
        round((overall_avg + 46.7) / 28.7, 1) if overall_avg > 0 else 0
    )

    # Weekday breakdown
    weekday_stats: dict[str, list] = {
        "Monday": [],
        "Tuesday": [],
        "Wednesday": [],
        "Thursday": [],
        "Friday": [],
        "Saturday": [],
        "Sunday": []
    }
    weekday_names = [
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday"
    ]
    for day_key in by_day:
        ts = datetime.fromisoformat(f"{day_key}T00:00:00Z")
        weekday = weekday_names[ts.weekday()]
        weekday_stats[weekday].extend(by_day[day_key])

    weekday_avgs = {
        day: round(sum(vals) / len(vals), 1) if vals else 0
        for day, vals in weekday_stats.items()
    }

    best_day = (
        min(daily_stats, key=lambda x: x["avg"]) if daily_stats else None
    )
    worst_day = (
        max(daily_stats, key=lambda x: x["avg"]) if daily_stats else None
    )

    return {
        "period_from": date_from,
        "period_to": date_to,
        "total_readings": len(all_readings),
        "days": daily_stats,
        "summary": {
            "overall_avg": round(overall_avg, 1),
            "overall_std_dev": round(overall_std_dev, 1),
            "overall_tir_pct": (
                round(
                    overall_in_range / len(all_readings) * 100, 1
                )
                if all_readings
                else 0
            ),
            "overall_titr_pct": (
                round(
                    overall_in_tight_range / len(all_readings) * 100,
                    1,
                )
                if all_readings
                else 0
            ),
            "overall_tir_low_pct": (
                round(
                    overall_below_70 / len(all_readings) * 100, 1
                )
                if all_readings
                else 0
            ),
            "overall_tir_high_pct": (
                round(
                    overall_above_180 / len(all_readings) * 100, 1
                )
                if all_readings
                else 0
            ),
            "estimated_hba1c": estimated_hba1c,
            "best_day": best_day["date"] if best_day else None,
            "best_day_avg": best_day["avg"] if best_day else None,
            "worst_day": worst_day["date"] if worst_day else None,
            "worst_day_avg": worst_day["avg"] if worst_day else None,
            "weekday_avgs": weekday_avgs,
        }
    }
