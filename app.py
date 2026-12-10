from datetime import date
from decimal import Decimal

import pandas as pd
import streamlit as st
from pydantic import ValidationError

from fundlens.analytics import (
    AnalysisReadinessStatus,
    AssetClass,
    ClassificationStatus,
    DisclosureStatus,
    FundAllocation,
    FundHoldingsSnapshot,
    Holding,
    InputReconciliationStatus,
    MarketCapClassification,
    PortfolioAllocation,
    PortfolioAnalysisResult,
    ResultStatus,
    SecurityIdentifierType,
    analyze_portfolio,
)

from fundlens.config import get_settings
from fundlens.database.read_service import (
    AnalysisReadySnapshot,
    DashboardDatabaseError,
    DashboardDatabaseNotFoundError,
    DashboardReadService,
    DashboardSchemaError,
    HoldingRecord,
    SnapshotSummary,
)
from fundlens.logging_config import configure_logging
from fundlens.sources.registry import (
    CapabilityName,
    OperationalStatus,
    PermissionStatus,
    PermissionUse,
    TechnicalStatus,
    load_registry,
)


_MAX_INVESTMENT_AMOUNT_INR = 1_000_000_000_000.0


def _asset_class_for_record(record: HoldingRecord) -> AssetClass:
    asset_type = record.asset_type.strip().upper().replace(" ", "_")
    if record.position_kind == "AGGREGATE":
        return AssetClass.AGGREGATE
    if record.position_kind == "BALANCE":
        if asset_type in {
            "CASH",
            "NET_CASH",
            "NET_CURRENT_ASSETS",
            "NET_RECEIVABLES_PAYABLES",
        }:
            return AssetClass.CASH
        return AssetClass.OTHER

    return {
        "EQUITY": AssetClass.EQUITY,
        "DOMESTIC_EQUITY": AssetClass.EQUITY,
        "FOREIGN_EQUITY": AssetClass.EQUITY,
        "DEBT": AssetClass.DEBT,
        "REPO_TREPS": AssetClass.DEBT,
        "CASH": AssetClass.CASH,
        "FUND_UNIT": AssetClass.FUND_UNIT,
        "MUTUAL_FUND_UNIT": AssetClass.FUND_UNIT,
        "DERIVATIVE": AssetClass.DERIVATIVE,
        "OTHER": AssetClass.OTHER,
    }.get(asset_type, AssetClass.UNCLASSIFIED)


def _to_analytics_snapshot(
    eligible: AnalysisReadySnapshot,
) -> FundHoldingsSnapshot:
    summary = eligible.summary
    if eligible.derivative_record_count:
        raise ValueError(
            "Snapshot has separately stored derivative disclosures that are not "
            "included in NAV holdings analysis."
        )
    if (
        summary.disclosure_scope != "COMPLETE_DISCLOSURE"
        or summary.reconciliation_status != "PASS"
        or summary.readiness_status != "READY"
        or not summary.is_active_revision
    ):
        raise ValueError("Snapshot no longer meets explicit analysis readiness.")
    if summary.weight_basis != "PERCENT_TO_NET_ASSETS":
        raise ValueError(
            f"Unsupported holdings weight basis: {summary.weight_basis}."
        )
    if not eligible.holdings:
        raise ValueError("Ready snapshot contains no holding records.")

    positions: list[Holding] = []
    for record in eligible.holdings:
        if (
            record.weight_parse_status != "PARSED"
            or record.weight_to_net_assets is None
        ):
            raise ValueError(
                f"Snapshot row {record.source_row} has no parsed NAV weight."
            )

        asset_class = _asset_class_for_record(record)
        sector = None
        sector_status = ClassificationStatus.UNKNOWN
        if asset_class == AssetClass.EQUITY and record.industry_or_rating:
            sector = record.industry_or_rating.strip() or None
            if sector is not None:
                sector_status = ClassificationStatus.UNVERIFIED

        isin = record.isin.strip() if record.isin and record.isin.strip() else None
        positions.append(
            Holding(
                security_identifier=isin,
                security_identifier_type=(
                    SecurityIdentifierType.ISIN if isin else None
                ),
                security_name=record.security_name,
                asset_class=asset_class,
                holding_weight_pct=Decimal(
                    str(record.weight_to_net_assets)
                )
                * Decimal("100"),
                sector=sector,
                sector_classification_status=sector_status,
                market_cap_classification=MarketCapClassification.UNKNOWN,
                market_cap_classification_status=ClassificationStatus.UNKNOWN,
            )
        )

    reporting_date = date.fromisoformat(summary.reporting_date)
    return FundHoldingsSnapshot(
        fund_identifier=f"{summary.scheme_name} · {summary.scheme_variant}",
        reporting_date=reporting_date,
        disclosure_status=DisclosureStatus.COMPLETE,
        reconciliation_status=InputReconciliationStatus.PASS,
        analysis_readiness_status=AnalysisReadinessStatus.READY,
        reported_total_weight_pct=Decimal(str(summary.reconciled_weight))
        * Decimal("100"),
        positions=tuple(positions),
    )


def _format_money(value: Decimal | None) -> str:
    return "Not available" if value is None else f"₹{value:,.2f}"


def _format_percent(value: Decimal | None) -> str:
    return "Not available" if value is None else f"{value:.4f}%"


def _render_portfolio_analysis(result: PortfolioAnalysisResult) -> None:
    quality = result.data_quality
    st.markdown("#### Data quality and coverage")
    quality_columns = st.columns(6)
    quality_columns[0].metric(
        "Allocated investment",
        _format_money(quality.total_allocated_investment_inr),
    )
    quality_columns[1].metric(
        "Holdings coverage",
        _format_percent(quality.total_holdings_coverage_pct),
    )
    quality_columns[2].metric(
        "Unclassified exposure",
        _format_money(quality.unclassified_exposure_amount_inr),
    )
    quality_columns[3].metric(
        "Missing identifier",
        _format_money(quality.missing_identifier_exposure_amount_inr),
    )
    quality_columns[4].metric(
        "Missing sector",
        _format_money(quality.missing_sector_exposure_amount_inr),
    )
    quality_columns[5].metric(
        "Missing market cap",
        _format_money(quality.missing_market_cap_exposure_amount_inr),
    )
    st.caption(
        f"Readiness: {quality.readiness_status.value} · "
        f"Reconciliation: {quality.reconciliation_status.value} · "
        f"{quality.measurements_note}"
    )
    for issue in quality.blocking_issues:
        st.error(issue)
    for warning in quality.warnings:
        st.warning(warning)

    stocks = result.combined_stock_exposure
    st.markdown("#### Combined stock exposure")
    st.caption(
        f"Status: {stocks.status.value} · {stocks.denominator_description}"
    )
    if stocks.status == ResultStatus.UNAVAILABLE:
        for issue in stocks.blocking_issues:
            st.error(issue)
    elif stocks.exposures:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Security identifier": item.security_identifier,
                        "Identifier type": item.security_identifier_type.value,
                        "Security": item.security_name,
                        "Portfolio exposure": _format_percent(
                            item.combined_exposure_pct
                        ),
                        "Exposure amount": _format_money(item.exposure_amount_inr),
                        "Funds holding": item.number_of_funds,
                        "Contributing funds": ", ".join(item.contributing_funds),
                    }
                    for item in stocks.exposures
                ]
            ),
            hide_index=True,
            use_container_width=True,
        )
    else:
        st.info("No identified equity securities were reported in these snapshots.")
    if stocks.excluded_positions:
        with st.expander(
            f"Unresolved and non-stock positions ({len(stocks.excluded_positions)})"
        ):
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Fund": item.fund_identifier,
                            "Position": item.security_name,
                            "Asset class": item.asset_class.value,
                            "Weight in fund": _format_percent(
                                item.holding_weight_pct
                            ),
                            "Portfolio amount": _format_money(
                                item.exposure_amount_inr
                            ),
                            "Reason": item.reason,
                        }
                        for item in stocks.excluded_positions
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )

    for section_title, section in (
        ("Sector exposure", result.sector_exposure),
        ("Market-cap exposure", result.market_cap_exposure),
    ):
        st.markdown(f"#### {section_title}")
        st.caption(
            f"Status: {section.status.value} · {section.denominator_description}"
        )
        non_classified_amount = (
            section.non_sector_exposure_amount_inr
            if section_title == "Sector exposure"
            else section.non_equity_exposure_amount_inr
        )
        if non_classified_amount is not None:
            st.caption(
                f"Exposure outside this classification: "
                f"{_format_money(non_classified_amount)}"
            )
        if section.status == ResultStatus.UNAVAILABLE:
            for issue in section.blocking_issues:
                st.error(issue)
        elif section.allocations:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Classification": item.category,
                            "Portfolio exposure": _format_percent(
                                item.exposure_pct_of_portfolio
                            ),
                            "Exposure amount": _format_money(
                                item.exposure_amount_inr
                            ),
                            "Funds": item.number_of_funds,
                        }
                        for item in section.allocations
                    ]
                ),
                hide_index=True,
                use_container_width=True,
            )
        else:
            st.info("No classified exposure is available.")

    st.markdown("#### Pairwise fund overlap")
    if not result.pairwise_overlaps:
        st.info("Select at least two eligible funds to calculate pairwise overlap.")
    else:
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Fund A": item.fund_a_identifier,
                        "Fund B": item.fund_b_identifier,
                        "Status": item.status.value,
                        "Equity overlap": _format_percent(item.overlap_pct),
                        "Common securities": item.common_security_count,
                        "Reason": "; ".join(item.blocking_issues) or "—",
                    }
                    for item in result.pairwise_overlaps
                ]
            ),
            hide_index=True,
            use_container_width=True,
        )
        for index, item in enumerate(result.pairwise_overlaps):
            if item.limitations:
                with st.expander(f"Overlap limitations · pair {index + 1}"):
                    for limitation in item.limitations:
                        st.write(limitation)

    concentration = result.concentration
    st.markdown("#### Concentration")
    st.caption(
        f"Status: {concentration.status.value} · "
        f"{concentration.denominator_description}"
    )
    concentration_columns = st.columns(4)
    concentration_columns[0].metric(
        "Top 5 stocks",
        _format_percent(concentration.top_5_stock_concentration_pct),
    )
    concentration_columns[1].metric(
        "Top 10 stocks",
        _format_percent(concentration.top_10_stock_concentration_pct),
    )
    concentration_columns[2].metric(
        "HHI (0–1)",
        (
            "Not available"
            if concentration.herfindahl_hirschman_index is None
            else f"{concentration.herfindahl_hirschman_index:.6f}"
        ),
    )
    concentration_columns[3].metric(
        "Effective holdings",
        (
            "Not meaningful"
            if concentration.effective_number_of_holdings is None
            else f"{concentration.effective_number_of_holdings:.2f}"
        ),
    )
    for issue in concentration.blocking_issues:
        st.error(issue)
    for warning in concentration.warnings:
        st.warning(warning)


settings = get_settings()
configure_logging(settings.log_level)

st.set_page_config(
    page_title="FundLens AI | Data Management",
    page_icon="📊",
    layout="wide",
)

st.markdown(
    """
    <style>
    .block-container {
        max-width: 1440px;
        padding-top: 2rem;
        padding-bottom: 3rem;
    }
    .fundlens-eyebrow {
        color: #67d4c2;
        font-size: 0.78rem;
        font-weight: 700;
        letter-spacing: 0.13em;
        text-transform: uppercase;
        margin-bottom: 0.4rem;
    }
    .fundlens-subtitle {
        color: #aab8ca;
        font-size: 1.05rem;
        margin-top: -0.5rem;
    }
    div[data-testid="stMetric"] {
        background: linear-gradient(145deg, #162235, #111a29);
        border: 1px solid #26364c;
        border-radius: 12px;
        padding: 1rem 1.1rem;
    }
    div[data-testid="stMetricLabel"] p {
        color: #aab8ca;
    }
    div[data-testid="stMetricValue"] {
        color: #f3f7fb;
    }
    div[data-testid="stTabs"] button {
        font-weight: 600;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

st.markdown('<div class="fundlens-eyebrow">Data management</div>', unsafe_allow_html=True)
st.title("FundLens AI")
st.markdown(
    '<div class="fundlens-subtitle">Look Beyond the Fund. Understand the Portfolio.</div>',
    unsafe_allow_html=True,
)
st.caption("Read-only dashboard · Source data is not changed by this page")

service = DashboardReadService(settings.database_path)
try:
    dashboard = service.load_dashboard()
except DashboardDatabaseNotFoundError as exc:
    st.error(str(exc))
    st.info("The dashboard will not create, import, or migrate a database.")
    st.stop()
except DashboardSchemaError as exc:
    st.error(str(exc))
    st.info("Use a separately approved database migration before opening this dashboard.")
    st.stop()
except DashboardDatabaseError as exc:
    st.error(str(exc))
    st.stop()

try:
    source_registry = load_registry()
except (OSError, ValueError) as exc:
    st.error(f"Could not load the source registry: {exc}")
    st.stop()

overview = dashboard.overview
overview_tab, explorer_tab, quality_tab, source_registry_tab, portfolio_tab = st.tabs(
    [
        "Overview",
        "Fund Explorer",
        "Data Quality",
        "Source Registry",
        "Portfolio Analytics",
    ]
)

with overview_tab:
    metric_columns = st.columns(4)
    metric_columns[0].metric("Imported schemes", overview.imported_schemes)
    metric_columns[1].metric("Snapshots", overview.snapshots)
    metric_columns[2].metric("Holding records", overview.holding_records)
    metric_columns[3].metric(
        "Analysis-ready snapshots",
        overview.analysis_ready_snapshots,
    )

    detail_columns = st.columns([1, 2])
    detail_columns[0].metric(
        "Latest reporting date",
        overview.latest_reporting_date or "—",
    )
    detail_columns[1].metric("Overall data quality", overview.data_quality_status)

    if overview.data_quality_status == "NO DATA":
        st.info("No imported snapshots are available in this database.")
    elif overview.data_quality_status == "BLOCKED":
        st.error(
            "One or more imports have blocking failures. Review the Data Quality tab."
        )
    elif overview.data_quality_status == "NEEDS REVIEW":
        st.warning(
            "Some snapshots are partial, unassessed, or have validation warnings. "
            "They are not represented as complete or analysis-ready."
        )
    else:
        st.success(
            "All imported snapshots currently meet the configured readiness checks."
        )

with explorer_tab:
    st.subheader("Imported fund snapshots")
    if not dashboard.snapshots:
        st.info("There are no imported fund snapshots to explore yet.")
    else:
        snapshot_by_id = {
            snapshot.snapshot_id: snapshot for snapshot in dashboard.snapshots
        }

        def _snapshot_label(snapshot_id: int) -> str:
            snapshot = snapshot_by_id[snapshot_id]
            return (
                f"{snapshot.scheme_name} · {snapshot.reporting_date} · "
                f"{snapshot.disclosure_scope.replace('_', ' ')}"
            )

        selected_snapshot_id = st.selectbox(
            "Select a snapshot",
            options=list(snapshot_by_id),
            format_func=_snapshot_label,
        )
        selected_snapshot = snapshot_by_id[selected_snapshot_id]

        status_columns = st.columns(3)
        status_columns[0].metric(
            "Disclosure scope",
            selected_snapshot.disclosure_scope.replace("_", " "),
        )
        status_columns[1].metric(
            "Reconciliation",
            selected_snapshot.reconciliation_status,
        )
        status_columns[2].metric(
            "Readiness",
            selected_snapshot.readiness_status,
        )
        st.caption(
            f"{selected_snapshot.holding_record_count} records · "
            f"{selected_snapshot.scheme_variant} · "
            f"Revision {selected_snapshot.revision_number} · "
            f"{'Active' if selected_snapshot.is_active_revision else 'Inactive'}"
        )

        if selected_snapshot.disclosure_scope == "PARTIAL_DISCLOSURE":
            st.warning(
                "Partial disclosure: the source may aggregate positions or omit "
                "securities. These records must not be treated as complete holdings."
            )
        if selected_snapshot.readiness_status != "READY":
            st.warning(
                f"Readiness is {selected_snapshot.readiness_status}; this snapshot "
                "is not verified for analysis."
            )

        with st.expander("Source and import provenance"):
            st.write(f"**Source:** {selected_snapshot.source_name or 'Not recorded'}")
            st.write(
                f"**File:** {selected_snapshot.original_filename or 'Not recorded'}"
            )
            st.write(
                f"**Retrieved (UTC):** "
                f"{selected_snapshot.retrieved_at_utc or 'Not recorded'}"
            )
            st.write(
                f"**Parser version:** "
                f"{selected_snapshot.parser_version or 'Not recorded'}"
            )
            if selected_snapshot.source_url:
                st.text(f"Source URL: {selected_snapshot.source_url}")

        records = service.get_snapshot_holdings(selected_snapshot_id)
        if not records:
            st.info("This snapshot has no holding records.")
        else:
            position_labels = {
                "SECURITY": "Individual security",
                "AGGREGATE": "Aggregate (not an identified issuer)",
                "BALANCE": "Balance / non-security",
                "INSTRUMENT": "Instrument",
            }
            weight_heading = (
                "Weight (% to net assets)"
                if selected_snapshot.weight_basis == "PERCENT_TO_NET_ASSETS"
                else f"Weight (basis: {selected_snapshot.weight_basis})"
            )
            holding_rows = []
            for record in records:
                if record.weight_to_net_assets is not None:
                    weight = f"{record.weight_to_net_assets * 100:.2f}%"
                elif record.raw_weight_value:
                    weight = f"Unresolved ({record.raw_weight_value})"
                else:
                    weight = "Not reported"
                holding_rows.append(
                    {
                        "Source row": record.source_row,
                        "Security / position": record.security_name,
                        "Asset type": record.asset_type,
                        "Position classification": position_labels.get(
                            record.position_kind,
                            record.position_kind,
                        ),
                        weight_heading: weight,
                        "ISIN": record.isin or "Not provided",
                        "Industry / rating": record.industry_or_rating or "—",
                    }
                )
            st.dataframe(
                pd.DataFrame(holding_rows),
                hide_index=True,
                use_container_width=True,
            )

with quality_tab:
    st.subheader("Import validation")
    validation_columns = st.columns(3)
    validation_columns[0].metric("PASS", overview.validation_passes)
    validation_columns[1].metric("WARNING", overview.validation_warnings)
    validation_columns[2].metric("FAIL", overview.validation_failures)

    if overview.partial_snapshots:
        st.warning(
            f"{overview.partial_snapshots} snapshot(s) are partial. "
            "Aggregate positions are not identified as individual securities."
        )
    if overview.unassessed_snapshots:
        st.warning(
            f"{overview.unassessed_snapshots} snapshot(s) have UNASSESSED readiness "
            "and are not analysis-ready."
        )
    if overview.blocked_snapshots:
        st.error(f"{overview.blocked_snapshots} snapshot(s) are blocked.")

    if not dashboard.validation_results:
        st.info("No validation results have been recorded.")
    else:
        validation_rows = [
            {
                "Scheme": result.scheme_name or "Import-level",
                "Reporting date": result.reporting_date or "—",
                "Check": result.check_name,
                "Result": result.result,
                "Observed": result.observed_value or "—",
                "Expected": result.expected_value or "—",
                "Blocks analysis": "Yes" if result.blocks_analysis else "No",
                "Details": result.message,
            }
            for result in dashboard.validation_results
        ]
        st.dataframe(
            pd.DataFrame(validation_rows),
            hide_index=True,
            use_container_width=True,
        )

    st.caption(
        "A missing ISIN is shown as not provided; it is never inferred. "
        "A passing weight reconciliation does not make a partial disclosure complete."
    )

with source_registry_tab:
    st.subheader("Registered data sources")
    sources_by_id = {
        source.source_id: source for source in source_registry.sources
    }
    organizations_by_id = {
        organization.organization_id: organization
        for organization in source_registry.organizations
    }
    rights_by_source_and_use = {
        (right.source_id, right.intended_use): right
        for right in source_registry.rights
    }

    route_verified_count = sum(
        source.technical_status == TechnicalStatus.ROUTE_VERIFIED
        for source in source_registry.sources
    )
    sample_verified_count = sum(
        source.technical_status == TechnicalStatus.SAMPLE_VERIFIED
        for source in source_registry.sources
    )
    unknown_commercial_count = sum(
        rights_by_source_and_use[
            (source.source_id, PermissionUse.COMMERCIAL_USE)
        ].status
        == PermissionStatus.UNKNOWN
        for source in source_registry.sources
    )
    production_enabled_count = sum(
        source.operational_status == OperationalStatus.PRODUCTION_ENABLED
        for source in source_registry.sources
    )

    source_metrics = st.columns(5)
    source_metrics[0].metric("Total registered sources", len(source_registry.sources))
    source_metrics[1].metric("Route-verified sources", route_verified_count)
    source_metrics[2].metric("Sample-verified sources", sample_verified_count)
    source_metrics[3].metric("Unknown commercial rights", unknown_commercial_count)
    source_metrics[4].metric("Production-enabled sources", production_enabled_count)
    st.caption(
        "Counts reflect exact statuses recorded in the registry. They do not grant "
        "or independently confirm commercial permission."
    )

    source_rows = []
    for source in source_registry.sources:
        commercial_right = rights_by_source_and_use[
            (source.source_id, PermissionUse.COMMERCIAL_USE)
        ]
        source_rows.append(
            {
                "Organization": organizations_by_id[source.organization_id].name,
                "Source name": source.source_name,
                "Technical status": source.technical_status.value,
                "Operational status": source.operational_status.value,
                "Commercial-use permission": commercial_right.status.value,
                "Last verified": (
                    source.last_verified_at.isoformat()
                    if source.last_verified_at
                    else "Not recorded"
                ),
            }
        )
    source_table = pd.DataFrame(source_rows)

    def _status_cell_style(value: object) -> str:
        status = str(value)
        if status == "UNKNOWN":
            return "color: #ffd166; background-color: #3a2f1e; font-weight: 700"
        if status in {"RESTRICTED", "EXPIRED", "BLOCKED"}:
            return "color: #ff8585; background-color: #3b2027; font-weight: 700"
        if status == "WRITTEN_APPROVAL_REQUIRED":
            return "color: #ffc078; background-color: #3a2b1d; font-weight: 700"
        if status == "ALLOWED_WITH_SCOPE":
            return "color: #78e0c3; background-color: #19372f; font-weight: 700"
        if status in {"ROUTE_VERIFIED", "SAMPLE_VERIFIED"}:
            return "color: #78e0c3; background-color: #19372f; font-weight: 700"
        if status in {"NOT_ENABLED", "UNVERIFIED", "DOCUMENTED"}:
            return "color: #c3ceda; background-color: #263345"
        if status == "PRODUCTION_ENABLED":
            return "color: #78e0c3; background-color: #19372f; font-weight: 700"
        return ""

    st.dataframe(
        source_table.style.map(
            _status_cell_style,
            subset=[
                "Technical status",
                "Operational status",
                "Commercial-use permission",
            ],
        ),
        hide_index=True,
        use_container_width=True,
    )

    source_ids = list(sources_by_id)
    selected_source_id = st.selectbox(
        "Inspect a source",
        options=source_ids,
        format_func=lambda source_id: (
            f"{organizations_by_id[sources_by_id[source_id].organization_id].name} · "
            f"{sources_by_id[source_id].source_name}"
        ),
    )
    selected_source = sources_by_id[selected_source_id]

    st.markdown(f"### {selected_source.source_name}")
    st.code(str(selected_source.official_url), language=None)
    st.write(
        "**Data categories:** "
        + (
            ", ".join(selected_source.data_categories)
            if selected_source.data_categories
            else "Not verified"
        )
    )
    st.write(
        "**Supported formats:** "
        + (
            ", ".join(item.value for item in selected_source.supported_formats)
            if selected_source.supported_formats
            else "Not verified"
        )
    )
    st.write(
        f"**Access:** {selected_source.access_method.value} · "
        f"**Authentication required:** "
        f"{'Unknown' if selected_source.authentication_required is None else selected_source.authentication_required} · "
        f"**Reporting frequency:** {selected_source.reporting_frequency} · "
        f"**Historical availability:** "
        f"{'Unknown' if selected_source.historical_availability is None else selected_source.historical_availability}"
    )

    st.markdown("#### Capabilities")
    capability_rows = []
    for capability_name in CapabilityName:
        assessment = getattr(selected_source.capabilities, capability_name.value)
        capability_rows.append(
            {
                "Capability": capability_name.value.replace("_", " ").title(),
                "Status": assessment.value.value,
                "Evidence references": (
                    ", ".join(assessment.evidence_ids)
                    if assessment.evidence_ids
                    else "No verification evidence"
                ),
            }
        )
    st.dataframe(
        pd.DataFrame(capability_rows).style.map(
            _status_cell_style,
            subset=["Status"],
        ),
        hide_index=True,
        use_container_width=True,
    )
    st.caption(
        "YES and NO are evidence-backed assessments. UNKNOWN means the capability "
        "has not been established; it is not treated as NO."
    )

    selected_evidence = [
        item
        for item in source_registry.evidence
        if item.source_id == selected_source_id
    ]
    st.markdown(f"#### Evidence ({len(selected_evidence)} records)")
    if not selected_evidence:
        st.info("No evidence records are associated with this source.")
    for item in selected_evidence:
        with st.expander(
            f"{item.evidence_id} · {item.evidence_type.value} · "
            f"checked {item.checked_at.isoformat()}",
        ):
            st.write(f"**Claim:** {item.claim}")
            st.write(f"**Evidence URL:** {item.evidence_url}")
            st.write(
                f"**Reporting date:** "
                f"{item.reporting_date.isoformat() if item.reporting_date else 'Not specified'}"
            )
            st.write(
                f"**Sample SHA-256:** {item.sample_sha256 or 'Not applicable'}"
            )
            st.write(f"**Verification notes:** {item.verification_notes}")

    selected_rights = sorted(
        (
            right
            for right in source_registry.rights
            if right.source_id == selected_source_id
        ),
        key=lambda right: list(PermissionUse).index(right.intended_use),
    )
    rights_rows = [
        {
            "Intended use": right.intended_use.value,
            "Status": right.status.value,
            "Scope": right.scope or "No scope recorded",
            "Evidence reference": right.evidence_id or "No evidence",
            "Effective date": (
                right.effective_date.isoformat()
                if right.effective_date
                else "Not specified"
            ),
            "Expiry date": (
                right.expiry_date.isoformat()
                if right.expiry_date
                else "Not specified"
            ),
            "Approval reference": right.approval_reference or "Not specified",
            "Notes": right.notes or "—",
        }
        for right in selected_rights
    ]
    st.markdown("#### Permissions")
    st.dataframe(
        pd.DataFrame(rights_rows).style.map(
            _status_cell_style,
            subset=["Status"],
        ),
        hide_index=True,
        use_container_width=True,
    )

    st.markdown("#### Eligibility")
    st.write(
        f"**Recorded operational status:** "
        f"{selected_source.operational_status.value}"
    )
    st.info(
        "This view does not make a production-eligibility decision because no "
        "product-specific scope, required capabilities, or required permission "
        "uses have been supplied. The status above is the registry's recorded "
        "state, not a new rights determination. Public access or a successful "
        "technical check does not imply commercial approval."
    )
    st.markdown("#### Notes and limitations")
    st.write(selected_source.notes or "No notes recorded.")

with portfolio_tab:
    st.subheader("Read-only portfolio analysis")
    analysis_ready_load_failed = False
    try:
        eligible_records = service.load_analysis_ready_snapshots()
    except DashboardDatabaseError as exc:
        st.error(f"Could not load analysis-ready holdings: {exc}")
        eligible_records = ()
        analysis_ready_load_failed = True

    eligible_by_fund: dict[str, tuple[AnalysisReadySnapshot, FundHoldingsSnapshot]] = {}
    excluded_reasons: list[str] = []
    for eligible_record in eligible_records:
        try:
            analytics_snapshot = _to_analytics_snapshot(eligible_record)
        except (ValueError, ValidationError) as exc:
            excluded_reasons.append(f"{eligible_record.summary.scheme_name}: {exc}")
            continue
        eligible_by_fund[analytics_snapshot.fund_identifier] = (
            eligible_record,
            analytics_snapshot,
        )

    if excluded_reasons:
        with st.expander(
            f"Snapshots excluded by additional input validation "
            f"({len(excluded_reasons)})"
        ):
            for reason in excluded_reasons:
                st.write(reason)

    if analysis_ready_load_failed:
        st.info(
            "Portfolio analysis is unavailable because eligible holdings "
            "could not be loaded."
        )
    elif not eligible_by_fund:
        st.info(
            "Portfolio analysis is unavailable until a complete, validated "
            "analysis-ready snapshot is onboarded. No current latest snapshots "
            "pass the readiness and input checks."
        )
    else:
        st.caption(
            "Candidates are the latest imported snapshot per scheme and variant, "
            "must pass readiness and input checks, and are synchronized by "
            "reporting date. No calendar-age staleness threshold is configured."
        )
        eligible_dates = sorted(
            {
                record.summary.reporting_date
                for record, _ in eligible_by_fund.values()
            },
            reverse=True,
        )
        selected_reporting_date = st.selectbox(
            "Common reporting date",
            options=eligible_dates,
            key="portfolio_reporting_date",
        )
        eligible_for_date = {
            fund_id: values
            for fund_id, values in eligible_by_fund.items()
            if values[0].summary.reporting_date == selected_reporting_date
        }
        selected_fund_ids = st.multiselect(
            "Select eligible funds",
            options=list(eligible_for_date),
            format_func=lambda fund_id: fund_id,
            key="portfolio_fund_selection",
        )

        investment_amounts: dict[str, float] = {}
        for fund_id in selected_fund_ids:
            snapshot_id = eligible_for_date[fund_id][0].summary.snapshot_id
            investment_amounts[fund_id] = st.number_input(
                f"Investment amount for {fund_id} (INR)",
                min_value=0.0,
                max_value=_MAX_INVESTMENT_AMOUNT_INR,
                value=0.0,
                step=1000.0,
                format="%.2f",
                key=f"portfolio_amount_{snapshot_id}",
            )

        if st.button("Analyze portfolio", type="primary"):
            if not selected_fund_ids:
                st.error("Select at least one eligible fund.")
            elif any(investment_amounts[fund_id] <= 0 for fund_id in selected_fund_ids):
                st.error("Each investment amount must be greater than zero.")
            else:
                try:
                    allocations = tuple(
                        FundAllocation(
                            fund_identifier=fund_id,
                            investment_amount_inr=Decimal(
                                str(investment_amounts[fund_id])
                            ),
                        )
                        for fund_id in selected_fund_ids
                    )
                    portfolio = PortfolioAllocation(
                        portfolio_id=(
                            f"dashboard-{selected_reporting_date.replace('-', '')}"
                        ),
                        reporting_date=date.fromisoformat(
                            selected_reporting_date
                        ),
                        fund_allocations=allocations,
                    )
                    snapshots = tuple(
                        eligible_for_date[fund_id][1]
                        for fund_id in selected_fund_ids
                    )
                    analysis_result = analyze_portfolio(portfolio, snapshots)
                except (ArithmeticError, ValueError, ValidationError) as exc:
                    st.error(f"Portfolio analysis could not be completed: {exc}")
                else:
                    _render_portfolio_analysis(analysis_result)
