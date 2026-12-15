"""Shared test fixtures.

`fresh_db` builds a brand-new Syncora database in a temporary folder, so tests
never touch your real db/syncora.db and always start from the same seed data.
"""
import pytest

import setup_db
from syncora import config


@pytest.fixture
def fresh_db(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(config, "INBOUND_DIR", tmp_path / "inbound")
    monkeypatch.setattr(config, "ARCHIVE_DIR", tmp_path / "inbound" / "archive")
    monkeypatch.setattr(config, "OUTBOUND_DIR", tmp_path / "outbound")
    monkeypatch.setattr(config, "SAP_OUTBOX_DIR", tmp_path / "sap_outbox")
    monkeypatch.setattr(config, "BUG_REPORT_DIR", tmp_path / "bug_reports")
    monkeypatch.setattr(config, "RCA_DIR", tmp_path / "rca")
    monkeypatch.setattr(config, "RUNBOOK_DIR", tmp_path / "runbooks")
    setup_db.main(run_nightly=False)   # tests decide themselves when jobs run
    return tmp_path
