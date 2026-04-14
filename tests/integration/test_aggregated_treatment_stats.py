"""Integration tests: aggregated treatment stats against real Nightscout."""

import importlib
import os
from datetime import datetime, timedelta, timezone

import pytest

# Integration test markers
INTEGRATION_URL = os.environ.get("NIGHTSCOUT_INTEGRATION_URL")
INTEGRATION_TOKEN = os.environ.get("NIGHTSCOUT_INTEGRATION_TOKEN")
SKIP_INTEGRATION = not (INTEGRATION_URL and INTEGRATION_TOKEN)


@pytest.fixture(autouse=True)
def setup_integration_env():
    """Configure Nightscout client module from integration env vars."""
    if not SKIP_INTEGRATION:
        os.environ["NIGHTSCOUT_URL"] = INTEGRATION_URL
        os.environ["NIGHTSCOUT_TOKEN"] = INTEGRATION_TOKEN

    import src.nightscout_client

    importlib.reload(src.nightscout_client)
    yield


@pytest.fixture
def treatment_range_with_data():
    """Pick a recent range and skip when no treatments exist."""
    from src.nightscout_client import get_treatments_by_range

    date_to_dt = datetime.now(timezone.utc)
    date_from_dt = date_to_dt - timedelta(days=180)
    date_from = date_from_dt.strftime("%Y-%m-%dT%H:%M:%SZ")
    date_to = date_to_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

    raw = get_treatments_by_range(date_from, date_to, count=999999)
    if not raw:
        pytest.skip("No treatments found in last 180 days on integration server")

    return date_from, date_to, raw


@pytest.mark.skipif(
    SKIP_INTEGRATION,
    reason=(
        "NIGHTSCOUT_INTEGRATION_URL and NIGHTSCOUT_INTEGRATION_TOKEN not set"
    ),
)
class TestAggregatedTreatmentStats:
    """Integration tests against real Nightscout treatments."""

    def test_range_summary_matches_treatment_oracle(
        self, treatment_range_with_data
    ):
        # Given: live treatments in a recent range and oracle baseline
        date_from, date_to, raw = treatment_range_with_data

        from src.nightscout_client import get_aggregated_treatment_stats
        from tests.utils.nightscout_report_oracle import (
            compute_treatment_distribution_oracle,
        )

        # When: computing batch treatment stats and oracle metrics
        result = get_aggregated_treatment_stats(date_from, date_to)
        oracle = compute_treatment_distribution_oracle(raw)

        # Then: summary metrics align with oracle
        assert result["total_treatments"] == oracle["total_treatments"]
        assert result["summary"] == oracle["summary"]

    def test_daily_breakdown_matches_treatment_oracle(
        self, treatment_range_with_data
    ):
        # Given: live treatments in a recent range and oracle baseline
        date_from, date_to, raw = treatment_range_with_data

        from src.nightscout_client import get_aggregated_treatment_stats
        from tests.utils.nightscout_report_oracle import (
            compute_treatment_distribution_oracle,
        )

        # When: computing batch treatment stats and oracle metrics
        result = get_aggregated_treatment_stats(date_from, date_to)
        oracle = compute_treatment_distribution_oracle(raw)

        # Then: per-day aggregates align with oracle
        assert result["days"] == oracle["days"]

