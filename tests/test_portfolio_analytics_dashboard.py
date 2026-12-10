from contextlib import closing
from pathlib import Path

from streamlit.testing.v1 import AppTest

from fundlens.database.connection import create_connection, initialize_database


APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def _create_database(tmp_path):
    database_path = initialize_database(tmp_path / "portfolio-dashboard.db")
    return database_path


def _seed_snapshot(
    database_path,
    *,
    scheme_name,
    reporting_date="2026-09-30",
    disclosure_scope="COMPLETE_DISCLOSURE",
    readiness_status="READY",
    reconciliation_status="PASS",
    is_active_revision=True,
    holdings=None,
    validation_failure=False,
    derivative_record=False,
):
    holdings = holdings or [
        (
            "Example Company",
            "EQUITY",
            "SECURITY",
            0.60,
            "INE000A01001",
            "Technology",
        ),
        ("Net Current Assets", "Net Current Assets", "BALANCE", 0.40, None, None),
    ]
    with closing(create_connection(database_path)) as connection:
        with connection:
            document_count = connection.execute(
                "SELECT COUNT(*) FROM source_documents"
            ).fetchone()[0]
            document_cursor = connection.execute(
                """
                INSERT INTO source_documents (
                    source_name, source_url, source_path, original_filename,
                    sha256, file_size_bytes, retrieved_at_utc, import_status,
                    error_message, parser_version
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'IMPORTED', NULL, ?)
                """,
                (
                    "Synthetic AMC source",
                    "https://example.test/holdings",
                    "synthetic.xlsx",
                    "synthetic.xlsx",
                    f"{document_count + 1:064x}",
                    100,
                    "2026-10-01T00:00:00+00:00",
                    "synthetic-test",
                ),
            )
            source_document_id = document_cursor.lastrowid
            snapshot_cursor = connection.execute(
                """
                INSERT INTO holdings_snapshots (
                    source_document_id, scheme_name, scheme_variant,
                    reporting_date, disclosure_scope, weight_basis,
                    reconciled_weight, reconciliation_status,
                    revision_number, is_active_revision,
                    analysis_readiness_status
                )
                VALUES (?, ?, 'Direct Growth', ?, ?, 'PERCENT_TO_NET_ASSETS',
                        1.0, ?, 1, ?, ?)
                """,
                (
                    source_document_id,
                    scheme_name,
                    reporting_date,
                    disclosure_scope,
                    reconciliation_status,
                    int(is_active_revision),
                    readiness_status,
                ),
            )
            snapshot_id = snapshot_cursor.lastrowid
            connection.executemany(
                """
                INSERT INTO holding_records (
                    snapshot_id, source_row, original_security_name,
                    asset_type, position_kind, weight_to_net_assets,
                    isin, industry_or_rating, weight_parse_status
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'PARSED')
                """,
                [
                    (
                        snapshot_id,
                        row_number,
                        security_name,
                        asset_type,
                        position_kind,
                        weight,
                        isin,
                        industry,
                    )
                    for row_number, (
                        security_name,
                        asset_type,
                        position_kind,
                        weight,
                        isin,
                        industry,
                    ) in enumerate(holdings, start=1)
                ],
            )
            if validation_failure:
                connection.execute(
                    """
                    INSERT INTO import_validation_results (
                        source_document_id, snapshot_id, check_name, result,
                        message, validated_at_utc, blocks_analysis
                    )
                    VALUES (?, ?, 'SYNTHETIC_FAILURE', 'FAIL',
                            'Synthetic failing validation.', ?, 0)
                    """,
                    (
                        source_document_id,
                        snapshot_id,
                        "2026-10-01T00:00:00+00:00",
                    ),
                )
            if derivative_record:
                connection.execute(
                    """
                    INSERT INTO derivative_records (
                        snapshot_id, source_row, instrument_name,
                        derivative_type, raw_source_values_json
                    )
                    VALUES (?, 99, 'Synthetic future', 'FUTURE', '{}')
                    """,
                    (snapshot_id,),
                )
    return snapshot_id


def _run_app(monkeypatch, database_path):
    monkeypatch.setenv("DATABASE_PATH", str(database_path))
    return AppTest.from_file(str(APP_PATH)).run()


def _select_and_analyze(app, fund_ids, amounts):
    app.multiselect[0].set_value(fund_ids).run()
    for widget, amount in zip(app.number_input, amounts):
        widget.set_value(amount)
    app.button[0].click().run()


def test_no_eligible_funds_shows_clear_empty_state(tmp_path, monkeypatch):
    database_path = _create_database(tmp_path)

    app = _run_app(monkeypatch, database_path)

    assert not app.exception
    assert any(
        "unavailable until a complete, validated analysis-ready snapshot"
        in item.value
        for item in app.info
    )


def test_ineligible_latest_snapshot_excludes_older_ready_snapshot(
    tmp_path,
    monkeypatch,
):
    database_path = _create_database(tmp_path)
    _seed_snapshot(database_path, scheme_name="Synthetic Fund")
    _seed_snapshot(
        database_path,
        scheme_name="Synthetic Fund",
        reporting_date="2026-10-31",
        disclosure_scope="PARTIAL_DISCLOSURE",
        readiness_status="UNASSESSED",
    )

    app = _run_app(monkeypatch, database_path)

    assert not app.exception
    assert any(
        "unavailable until a complete, validated analysis-ready snapshot"
        in item.value
        for item in app.info
    )
    assert not app.multiselect


def test_failed_validation_snapshot_cannot_enter_analytics(tmp_path, monkeypatch):
    database_path = _create_database(tmp_path)
    _seed_snapshot(
        database_path,
        scheme_name="Synthetic Failed Fund",
        validation_failure=True,
    )

    app = _run_app(monkeypatch, database_path)

    assert not app.exception
    assert not app.multiselect
    assert any(
        "unavailable until a complete, validated analysis-ready snapshot"
        in item.value
        for item in app.info
    )


def test_separately_stored_derivatives_are_not_silently_omitted(
    tmp_path,
    monkeypatch,
):
    database_path = _create_database(tmp_path)
    _seed_snapshot(
        database_path,
        scheme_name="Synthetic Derivative Fund",
        derivative_record=True,
    )

    app = _run_app(monkeypatch, database_path)

    assert not app.exception
    assert not app.multiselect
    assert any(
        "Snapshots excluded by additional input validation" in item.label
        for item in app.expander
    )


def test_synthetic_eligible_funds_can_be_analyzed(tmp_path, monkeypatch):
    database_path = _create_database(tmp_path)
    _seed_snapshot(database_path, scheme_name="Synthetic Fund A")
    _seed_snapshot(
        database_path,
        scheme_name="Synthetic Fund B",
        holdings=[
            ("Example Company", "EQUITY", "SECURITY", 0.40, "INE000A01001", "Technology"),
            ("Second Company", "EQUITY", "SECURITY", 0.20, "INE000B01001", "Finance"),
            ("Net Current Assets", "Net Current Assets", "BALANCE", 0.40, None, None),
        ],
    )

    app = _run_app(monkeypatch, database_path)
    _select_and_analyze(
        app,
        [
            "Synthetic Fund A · Direct Growth",
            "Synthetic Fund B · Direct Growth",
        ],
        [1000.0, 2000.0],
    )

    assert not app.exception
    metrics = {metric.label: metric.value for metric in app.metric}
    assert metrics["Allocated investment"] == "₹3,000.00"
    assert metrics["Holdings coverage"] == "100.0000%"
    dataframe_columns = [
        set(frame.value.columns)
        for frame in app.dataframe
        if hasattr(frame.value, "columns")
    ]
    assert any("Security identifier" in columns for columns in dataframe_columns)
    assert any("Classification" in columns for columns in dataframe_columns)
    assert any("Equity overlap" in columns for columns in dataframe_columns)
    assert any(
        "UNKNOWN" in str(frame.value)
        for frame in app.dataframe
    )
    assert any(
        "Status: AVAILABLE" in item.value
        for item in app.caption
    )


def test_zero_investment_is_rejected(tmp_path, monkeypatch):
    database_path = _create_database(tmp_path)
    _seed_snapshot(database_path, scheme_name="Synthetic Fund")

    app = _run_app(monkeypatch, database_path)
    _select_and_analyze(
        app,
        ["Synthetic Fund · Direct Growth"],
        [0.0],
    )

    assert not app.exception
    assert any(
        "Each investment amount must be greater than zero." in item.value
        for item in app.error
    )


def test_analytics_failure_is_shown_without_dashboard_exception(
    tmp_path,
    monkeypatch,
):
    import fundlens.analytics

    database_path = _create_database(tmp_path)
    _seed_snapshot(database_path, scheme_name="Synthetic Fund")

    def fail_analysis(*args, **kwargs):
        raise ValueError("Synthetic analytics failure.")

    monkeypatch.setattr(fundlens.analytics, "analyze_portfolio", fail_analysis)
    app = _run_app(monkeypatch, database_path)
    _select_and_analyze(
        app,
        ["Synthetic Fund · Direct Growth"],
        [1000.0],
    )

    assert not app.exception
    assert any(
        "Synthetic analytics failure." in item.value
        for item in app.error
    )
