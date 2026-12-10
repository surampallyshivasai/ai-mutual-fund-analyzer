from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from fundlens.database.connection import initialize_database
from fundlens.sources.registry import load_registry


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


@pytest.fixture
def dashboard_app(tmp_path, monkeypatch):
    database_path = initialize_database(tmp_path / "dashboard.db")
    monkeypatch.setenv("DATABASE_PATH", str(database_path))

    app = AppTest.from_file(str(APP_PATH)).run()

    assert not app.exception
    return app


def test_source_registry_tab_represents_every_registered_source(dashboard_app):
    registry = load_registry()
    app = dashboard_app

    assert [tab.label for tab in app.tabs] == [
        "Overview",
        "Fund Explorer",
        "Data Quality",
        "Source Registry",
        "Portfolio Analytics",
    ]

    source_table = app.dataframe[0].value
    assert len(source_table) == len(registry.sources)
    assert set(source_table["Source name"]) == {
        source.source_name for source in registry.sources
    }

    metrics = {metric.label: metric.value for metric in app.metric}
    assert metrics["Total registered sources"] == str(len(registry.sources))
    assert metrics["Route-verified sources"] == "1"
    assert metrics["Sample-verified sources"] == "2"
    assert metrics["Unknown commercial rights"] == "16"
    assert metrics["Production-enabled sources"] == "0"


def test_unknown_commercial_permissions_remain_visible(dashboard_app):
    source_table = dashboard_app.dataframe[0].value

    assert "UNKNOWN" in set(source_table["Commercial-use permission"])
    assert (
        source_table["Commercial-use permission"]
        .astype(str)
        .str.contains("UNKNOWN")
        .any()
    )


def test_restricted_amfi_permissions_remain_visible(dashboard_app):
    app = dashboard_app
    app.selectbox[0].select("amfi-nav-reference")
    app.run()

    rights_table = app.dataframe[2].value
    statuses = set(rights_table["Status"])

    assert "RESTRICTED" in statuses
    assert "WRITTEN_APPROVAL_REQUIRED" in statuses
    assert len(rights_table) == 7


def test_no_seeded_source_is_presented_as_production_enabled(dashboard_app):
    app = dashboard_app
    source_table = app.dataframe[0].value
    operational_statuses = set(source_table["Operational status"])

    assert operational_statuses == {"NOT_ENABLED"}
    assert any(
        "not a new rights determination" in info.value
        for info in app.info
    )
