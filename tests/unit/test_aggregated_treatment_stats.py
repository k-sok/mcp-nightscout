"""Test aggregated treatment statistics (batch queries)."""

from datetime import datetime, timedelta
from unittest.mock import patch

from src.nightscout_client import get_aggregated_treatment_stats
from src.server import get_treatment_stats_batch


def sample_treatments(start_date: str, days: int = 3) -> list[dict]:
    """Helper: create sample treatment events over several days."""
    base = datetime.fromisoformat(start_date.replace("Z", "+00:00"))
    treatments = []

    for day_offset in range(days):
        day = base + timedelta(days=day_offset)
        treatments.append(
            {
                "created_at": day.isoformat().replace("+00:00", "Z"),
                "eventType": "Meal Bolus",
                "insulin": 3.0 + day_offset,
                "carbs": 40 + day_offset * 5,
            }
        )
        treatments.append(
            {
                "created_at": (day + timedelta(hours=4)).isoformat().replace(
                    "+00:00", "Z"
                ),
                "eventType": "Correction Bolus",
                "insulin": 1.0,
            }
        )

    return treatments


class TestAggregatedTreatmentStats:
    """Given-When-Then tests for batch treatment statistics."""

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_empty_range_returns_well_formed_zero_summary(
        self, mock_get_treatments
    ):
        # Given: no treatments in date range
        mock_get_treatments.return_value = []

        # When: requesting aggregated treatment stats
        result = get_aggregated_treatment_stats(
            "2026-01-01T00:00:00Z", "2026-01-02T23:59:59Z"
        )

        # Then: response is empty but keeps expected shape
        assert result["days"] == []
        assert result["total_treatments"] == 0
        assert result["summary"]["total_bolus_units"] == 0.0
        assert result["summary"]["total_carbs_g"] == 0.0
        assert result["summary"]["avg_daily_bolus_units"] == 0.0

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_daily_stats_include_carbs_bolus_counts_and_averages(
        self, mock_get_treatments
    ):
        # Given: one day with two bolus events and one meal
        mock_get_treatments.return_value = [
            {
                "created_at": "2026-01-05T08:00:00Z",
                "insulin": 4,
                "carbs": 60,
            },
            {
                "created_at": "2026-01-05T12:00:00Z",
                "insulin": 2,
            },
        ]

        # When: requesting aggregated treatment stats
        result = get_aggregated_treatment_stats(
            "2026-01-05T00:00:00Z", "2026-01-05T23:59:59Z"
        )

        # Then: day metrics are aggregated as expected
        day = result["days"][0]
        assert day["date"] == "2026-01-05"
        assert day["total_bolus_units"] == 6.0
        assert day["total_carbs_g"] == 60.0
        assert day["bolus_count"] == 2
        assert day["meal_count"] == 1
        assert day["avg_carbs_per_meal"] == 60.0

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_combo_bolus_relative_is_added_to_total_bolus(
        self, mock_get_treatments
    ):
        # Given: one combo bolus treatment with insulin + relative
        mock_get_treatments.return_value = [
            {
                "created_at": "2026-01-06T10:00:00Z",
                "insulin": 3,
                "relative": 1.5,
            }
        ]

        # When: requesting aggregated treatment stats
        result = get_aggregated_treatment_stats(
            "2026-01-06T00:00:00Z", "2026-01-06T23:59:59Z"
        )

        # Then: bolus includes both insulin and relative components
        day = result["days"][0]
        assert day["total_bolus_units"] == 4.5
        assert day["bolus_count"] == 1

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_treatments_without_valid_timestamp_are_ignored(
        self, mock_get_treatments
    ):
        # Given: one valid and two invalid timestamp treatments
        mock_get_treatments.return_value = [
            {
                "created_at": "2026-01-07T09:00:00Z",
                "insulin": 2,
                "carbs": 20,
            },
            {"created_at": "not-a-date", "insulin": 9, "carbs": 200},
            {"insulin": 8, "carbs": 150},
        ]

        # When: requesting aggregated treatment stats
        result = get_aggregated_treatment_stats(
            "2026-01-07T00:00:00Z", "2026-01-07T23:59:59Z"
        )

        # Then: only the valid treatment contributes to metrics
        assert result["total_treatments"] == 1
        day = result["days"][0]
        assert day["total_bolus_units"] == 2.0
        assert day["total_carbs_g"] == 20.0
        assert day["treatments_count"] == 1

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_summary_weekday_averages_group_days_by_weekday(
        self, mock_get_treatments
    ):
        # Given: two Mondays with different bolus/carbs totals
        mock_get_treatments.return_value = [
            {
                "created_at": "2026-01-05T08:00:00Z",
                "insulin": 2,
                "carbs": 20,
            },
            {
                "created_at": "2026-01-12T08:00:00Z",
                "insulin": 4,
                "carbs": 40,
            },
        ]

        # When: requesting aggregated treatment stats
        result = get_aggregated_treatment_stats(
            "2026-01-05T00:00:00Z", "2026-01-12T23:59:59Z"
        )

        # Then: Monday average is computed across both Monday days
        monday = result["summary"]["weekday_avgs"]["Monday"]
        assert monday["avg_daily_bolus_units"] == 3.0
        assert monday["avg_daily_carbs_g"] == 30.0

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_range_is_fetched_once_with_high_count_limit(
        self, mock_get_treatments
    ):
        # Given: multi-day treatments
        mock_get_treatments.return_value = sample_treatments(
            "2026-02-01T00:00:00Z", days=5
        )

        # When: requesting batch treatment stats
        get_aggregated_treatment_stats(
            "2026-02-01T00:00:00Z", "2026-02-05T23:59:59Z"
        )

        # Then: exactly one range query is used with high count cap
        mock_get_treatments.assert_called_once_with(
            "2026-02-01T00:00:00Z",
            "2026-02-05T23:59:59Z",
            count=999999,
        )

    @patch("src.server.get_aggregated_treatment_stats")
    def test_server_tool_delegates_to_client_aggregation(
        self, mock_get_aggregated
    ):
        # Given: client aggregation response
        mock_get_aggregated.return_value = {"ok": True}

        # When: calling MCP tool function
        result = get_treatment_stats_batch(
            "2026-02-10T00:00:00Z", "2026-02-11T23:59:59Z"
        )

        # Then: server tool delegates unchanged to client layer
        mock_get_aggregated.assert_called_once_with(
            "2026-02-10T00:00:00Z",
            "2026-02-11T23:59:59Z",
            time_start=None,
            time_end=None,
            days_of_week=None,
        )
        assert result == {"ok": True}

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_summary_metrics_are_aggregated_correctly_for_two_day_mix(
        self, mock_get_treatments
    ):
        # Given: mixed treatment data over two days
        mock_get_treatments.return_value = [
            {
                "created_at": "2026-03-01T08:00:00Z",
                "insulin": 2,
                "carbs": 20,
            },
            {
                "created_at": "2026-03-01T13:00:00Z",
                "insulin": 1,
            },
            {
                "created_at": "2026-03-02T08:00:00Z",
                "insulin": 3,
                "relative": 0.5,
                "carbs": 50,
            },
        ]

        # When: computing batch treatment stats
        result = get_aggregated_treatment_stats(
            "2026-03-01T00:00:00Z", "2026-03-02T23:59:59Z"
        )

        # Then: daily and summary values match explicit expectations
        assert result["total_treatments"] == 3
        assert result["days"] == [
            {
                "date": "2026-03-01",
                "total_bolus_units": 3.0,
                "total_carbs_g": 20.0,
                "bolus_count": 2,
                "meal_count": 1,
                "avg_carbs_per_meal": 20.0,
                "treatments_count": 2,
            },
            {
                "date": "2026-03-02",
                "total_bolus_units": 3.5,
                "total_carbs_g": 50.0,
                "bolus_count": 1,
                "meal_count": 1,
                "avg_carbs_per_meal": 50.0,
                "treatments_count": 1,
            },
        ]
        assert result["summary"] == {
            "days_with_treatments": 2,
            "total_bolus_units": 6.5,
            "total_carbs_g": 70.0,
            "total_bolus_events": 3,
            "total_meal_events": 2,
            "avg_daily_bolus_units": 3.2,
            "avg_daily_carbs_g": 35.0,
            "avg_carbs_per_meal": 35.0,
            "weekday_avgs": {
                "Sunday": {
                    "avg_daily_bolus_units": 3.0,
                    "avg_daily_carbs_g": 20.0,
                },
                "Monday": {
                    "avg_daily_bolus_units": 3.5,
                    "avg_daily_carbs_g": 50.0,
                },
            },
        }
