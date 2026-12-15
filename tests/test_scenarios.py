"""Every failure scenario must: break something, leave its error code in the logs, and reset cleanly."""
import pytest

from syncora import scenarios
from syncora.db import query_df
from syncora.jobs import run_nightly

EXPECTED_CODE = {1: "IMP-004", 2: "IMP-002", 3: "PLN-003", 4: "PLN-002", 5: "PRC-002", 6: "EXP-001"}


@pytest.mark.parametrize("scenario_id", sorted(scenarios.SCENARIOS))
def test_inject_and_reset(fresh_db, scenario_id):
    run_nightly()                                   # normal night first
    s = scenarios.SCENARIOS[scenario_id]
    assert not s.is_active()

    scenarios.inject(scenario_id)
    assert s.is_active()
    codes = set(query_df("SELECT error_code FROM app_logs").error_code.dropna())
    assert EXPECTED_CODE[scenario_id] in codes
    ticket = query_df("SELECT status FROM tickets WHERE scenario_id = ?", (scenario_id,))
    assert list(ticket.status) == ["New"]           # the customer raised exactly one ticket

    scenarios.reset(scenario_id)
    assert not s.is_active()
    assert not scenarios.status().active.any()      # nothing else was left broken
    ticket = query_df("SELECT status FROM tickets WHERE scenario_id = ?", (scenario_id,))
    assert list(ticket.status) == ["Closed"]        # withdrawn, since the problem is gone
