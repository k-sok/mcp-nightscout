"""Test treatment filtering by time window and weekdays."""

from unittest.mock import patch
from src.nightscout_client import get_aggregated_treatment_stats
from src.server import get_treatment_stats_batch


class TestTreatmentFiltering:
    """Given-When-Then tests for treatment filtering logic."""

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_filter_by_time_window_includes_only_matching_treatments(
        self, mock_get_treatments
    ):
        # Given: treatments across different times of day
        mock_get_treatments.return_value = [
            {"created_at": "2026-01-10T07:59:00Z", "carbs": 10},  # Before
            {"created_at": "2026-01-10T08:00:00Z", "carbs": 20},  # Start
            {"created_at": "2026-01-10T09:30:00Z", "carbs": 30},  # Middle
            {"created_at": "2026-01-10T10:00:00Z", "carbs": 40},  # End
            {"created_at": "2026-01-10T10:01:00Z", "carbs": 50},  # After
        ]

        # When: requesting stats for breakfast window (08:00 - 10:00)
        result = get_aggregated_treatment_stats(
            "2026-01-10T00:00:00Z",
            "2026-01-10T23:59:59Z",
            time_start="08:00",
            time_end="10:00",
        )

        # Then: only the 3 treatments within the window are counted
        assert result["total_treatments"] == 3
        assert result["summary"]["total_carbs_g"] == 90.0  # 20 + 30 + 40
        assert result["filters"]["time_start"] == "08:00"
        assert result["filters"]["time_end"] == "10:00"

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_filter_by_days_of_week_separates_school_days_from_weekend(
        self, mock_get_treatments
    ):
        # Given: treatments on a Friday (2026-01-09) and a Saturday (2026-01-10)
        mock_get_treatments.return_value = [
            {"created_at": "2026-01-09T12:00:00Z", "carbs": 50},  # Friday
            {"created_at": "2026-01-10T12:00:00Z", "carbs": 100},  # Saturday
        ]

        # When: filtering for only weekdays (0=Mon, 4=Fri)
        result = get_aggregated_treatment_stats(
            "2026-01-09T00:00:00Z",
            "2026-01-10T23:59:59Z",
            days_of_week=[0, 1, 2, 3, 4],
        )

        # Then: only the Friday treatment is included
        assert result["total_treatments"] == 1
        assert result["summary"]["total_carbs_g"] == 50.0
        assert len(result["days"]) == 1
        assert result["days"][0]["date"] == "2026-01-09"

    @patch("src.nightscout_client.get_treatments_by_range")
    def test_combined_time_and_weekday_filter_works_correctly(
        self, mock_get_treatments
    ):
        # Given: complex mix of treatments
        mock_get_treatments.return_value = [
            {"created_at": "2026-01-09T08:00:00Z", "carbs": 10},  # Fri, In
            {"created_at": "2026-01-09T20:00:00Z", "carbs": 20},  # Fri, Out
            {"created_at": "2026-01-10T08:00:00Z", "carbs": 30},  # Sat, In
            {"created_at": "2026-01-10T20:00:00Z", "carbs": 40},  # Sat, Out
        ]

        # When: filtering for Friday Breakfast (0=Mon, 4=Fri)
        result = get_aggregated_treatment_stats(
            "2026-01-09T00:00:00Z",
            "2026-01-10T23:59:59Z",
            time_start="07:00",
            time_end="10:00",
            days_of_week=[4],
        )

        # Then: only the Friday breakfast treatment matches
        assert result["total_treatments"] == 1
        assert result["summary"]["total_carbs_g"] == 10.0

    @patch("src.server.get_aggregated_treatment_stats")
    def test_server_tool_delegates_filtering_parameters(
        self, mock_get_aggregated
    ):
        # Given: complex filtering parameters
        mock_get_aggregated.return_value = {"ok": True}

        # When: calling the MCP tool via server layer
        result = get_treatment_stats_batch(
            "2026-01-01T00:00:00Z",
            "2026-01-01T23:59:59Z",
            time_start="08:00",
            time_end="10:00",
            days_of_week=[0, 1],
        )

        # Then: parameters are passed exactly as received
        mock_get_aggregated.assert_called_once_with(
            "2026-01-01T00:00:00Z",
            "2026-01-01T23:59:59Z",
            time_start="08:00",
            time_end="10:00",
            days_of_week=[0, 1],
        )
        assert result == {"ok": True}
