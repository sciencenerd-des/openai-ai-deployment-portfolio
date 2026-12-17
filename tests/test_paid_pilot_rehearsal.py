"""Exercise the operator's paid-pilot checks with synthetic data only."""
import subprocess
import sys

import pytest

from scripts.rehearse_paid_pilot import SCENARIOS, rehearse


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_dry_run_outcomes(scenario):
    result = rehearse(scenario)
    if scenario == "paid":
        assert result == "eligible for manual review"
    else:
        assert result.startswith("hold:")


@pytest.mark.parametrize(("scenario", "status"), [("paid", 0), ("replay", 1), ("live", 2)])
def test_cli_never_grants_access_or_accepts_live_input(scenario, status):
    completed = subprocess.run(
        [sys.executable, "-m", "scripts.rehearse_paid_pilot", scenario],
        capture_output=True, text=True, check=False,
    )
    assert completed.returncode == status
    if status in (0, 1):
        assert "SYNTHETIC CHECK ONLY" in completed.stdout
        assert "no access granted" in completed.stdout
    else:
        assert not completed.stdout
