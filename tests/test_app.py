"""Smoke tests for the Streamlit pages: each page renders without an exception (no browser needed),
and the Approve button on the Tickets page really applies the fix."""
import pytest
from streamlit.testing.v1 import AppTest

from syncora import config, scenarios, tickets
from syncora.db import query_df
from syncora.jobs import run_nightly
from test_ai import _pack_size_case, _proposal_awaiting_approval

PAGES = ["dashboard", "inventory", "retail", "price", "logs_jobs", "break_things", "tickets", "knowledge_base"]


def _page(name: str) -> AppTest:
    return AppTest.from_file(str(config.ROOT / "app_pages" / f"{name}.py"), default_timeout=60)


@pytest.mark.parametrize("name", PAGES)
def test_page_renders(fresh_db, name):
    run_nightly()
    scenarios.inject(3)                    # so there is an open ticket and a warning to show
    at = _page(name).run()
    assert not at.exception, at.exception


def test_approve_button_applies_fix(fresh_db):
    run_nightly()
    scenarios.inject(3)
    ticket_id = query_df("SELECT ticket_id FROM tickets WHERE scenario_id = 3").ticket_id[0]
    inv_id = _proposal_awaiting_approval(ticket_id, *_pack_size_case())

    at = _page("tickets").run()
    at.selectbox[0].set_value(ticket_id).run()
    at.button(key=f"approve_{inv_id}").click().run()

    assert not at.exception, at.exception
    assert tickets.get_ticket(ticket_id)["status"] == "Resolved"
    assert not scenarios.SCENARIOS[3].is_active()
