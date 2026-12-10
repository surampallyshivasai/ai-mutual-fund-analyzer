import copy
import json
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from fundlens.sources.registry import (
    CapabilityName,
    CapabilityValue,
    EvidenceType,
    OperationalStatus,
    PermissionStatus,
    PermissionUse,
    Registry,
    evaluate_eligibility,
    load_registry,
)


REGISTRY_PATH = (
    Path(__file__).resolve().parents[1]
    / "fundlens"
    / "sources"
    / "registry.json"
)
AS_OF = date(2026, 12, 10)
TEST_SCOPE = "fundlens-commercial-public-derived-results"
PRODUCTION_USES = [
    PermissionUse.ACCESS,
    PermissionUse.DOWNLOAD,
    PermissionUse.HISTORICAL_STORAGE,
    PermissionUse.INTERNAL_ANALYSIS,
    PermissionUse.DERIVED_DISPLAY,
    PermissionUse.COMMERCIAL_USE,
]


def _registry_payload():
    return json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))


def _test_only_grant(payload, *, expiry_date=None, mismatch_use=None):
    source_id = "ppfas-ppfcf-portfolio"
    payload["evidence"].append(
        {
            "evidence_id": "test-only-synthetic-contract",
            "source_id": source_id,
            "evidence_type": "CONTRACT",
            "claim": "Synthetic permission evidence used only to test the gate.",
            "evidence_url": "https://example.com/test-only-contract",
            "checked_at": AS_OF.isoformat(),
            "verification_notes": "Test fixture only; not a real permission or contract.",
        }
    )
    for intended_use in PRODUCTION_USES:
        scope = TEST_SCOPE
        if intended_use == mismatch_use:
            scope = "different-test-scope"
        payload["rights"][source_id][intended_use.value] = {
            "status": PermissionStatus.ALLOWED_WITH_SCOPE.value,
            "scope": scope,
            "evidence_id": "test-only-synthetic-contract",
            "effective_date": "2026-01-01",
            "expiry_date": expiry_date,
            "approval_reference": "TEST-FIXTURE-ONLY",
            "notes": "Synthetic test data; not a permission grant.",
        }
    return Registry.model_validate(payload)


def test_loads_valid_offline_registry_and_seeds_all_sources():
    registry = load_registry()

    assert len(registry.organizations) == 17
    assert len(registry.sources) == 17
    assert len(registry.rights) == 17 * len(PermissionUse)
    assert all(
        source.operational_status == OperationalStatus.NOT_ENABLED
        for source in registry.sources
    )
    assert registry.sources[0].capabilities.latest_nav.value == CapabilityValue.UNKNOWN


@pytest.mark.parametrize(
    ("collection", "duplicate_item"),
    [
        ("organizations", {"organization_id": "ppfas"}),
        ("sources", {"source_id": "ppfas-ppfcf-portfolio"}),
        ("evidence", {"evidence_id": "ppfas-archive-page"}),
    ],
)
def test_duplicate_registry_ids_are_rejected(collection, duplicate_item):
    payload = _registry_payload()
    existing = next(
        item
        for item in payload[collection]
        if next(iter(duplicate_item)) in item
        and item[next(iter(duplicate_item))] == duplicate_item[next(iter(duplicate_item))]
    )
    payload[collection].append(copy.deepcopy(existing))

    with pytest.raises(ValidationError, match="Duplicate"):
        Registry.model_validate(payload)


def test_missing_organization_reference_is_rejected():
    payload = _registry_payload()
    payload["sources"][0]["organization_id"] = "missing-org"

    with pytest.raises(ValidationError, match="missing organization"):
        Registry.model_validate(payload)


def test_invalid_source_url_is_rejected():
    payload = _registry_payload()
    payload["sources"][0]["official_url"] = "not-a-url"

    with pytest.raises(ValidationError):
        Registry.model_validate(payload)


def test_invalid_capability_value_is_rejected():
    payload = _registry_payload()
    payload["sources"][0]["capabilities"]["latest_holdings"]["value"] = "MAYBE"

    with pytest.raises(ValidationError):
        Registry.model_validate(payload)


def test_verified_capability_requires_evidence():
    payload = _registry_payload()
    payload["sources"][0]["capabilities"]["equity_isin"]["evidence_ids"] = []

    with pytest.raises(ValidationError, match="requires evidence"):
        Registry.model_validate(payload)


def test_missing_rights_record_is_rejected():
    payload = _registry_payload()
    del payload["rights"]["ppfas-ppfcf-portfolio"]["COMMERCIAL_USE"]

    with pytest.raises(ValidationError, match="missing rights records"):
        Registry.model_validate(payload)


def test_sample_verified_status_requires_a_real_sample_or_test_result():
    payload = _registry_payload()
    mfapi = next(
        source for source in payload["sources"] if source["source_id"] == "mfapi-nav-api"
    )
    mfapi["technical_status"] = "SAMPLE_VERIFIED"

    with pytest.raises(ValidationError, match="lacks appropriate evidence"):
        Registry.model_validate(payload)


def test_unknown_commercial_rights_block_production():
    registry = load_registry()
    decision = evaluate_eligibility(
        registry,
        "ppfas-ppfcf-portfolio",
        [CapabilityName.LATEST_HOLDINGS, CapabilityName.EQUITY_ISIN],
        PRODUCTION_USES,
        TEST_SCOPE,
        AS_OF,
        requested_status=OperationalStatus.PRODUCTION_ENABLED,
    )

    assert decision.status == OperationalStatus.BLOCKED
    assert any("COMMERCIAL_USE is UNKNOWN" in reason for reason in decision.reasons)


def test_expired_permission_blocks_production():
    payload = _registry_payload()
    registry = _test_only_grant(payload, expiry_date="2026-12-09")
    decision = evaluate_eligibility(
        registry,
        "ppfas-ppfcf-portfolio",
        [CapabilityName.LATEST_HOLDINGS, CapabilityName.EQUITY_ISIN],
        PRODUCTION_USES,
        TEST_SCOPE,
        AS_OF,
    )

    assert decision.status == OperationalStatus.BLOCKED
    assert any("COMMERCIAL_USE is expired" in reason for reason in decision.reasons)


def test_permission_scope_must_exactly_match_product_scope():
    payload = _registry_payload()
    registry = _test_only_grant(
        payload,
        mismatch_use=PermissionUse.DERIVED_DISPLAY,
    )
    decision = evaluate_eligibility(
        registry,
        "ppfas-ppfcf-portfolio",
        [CapabilityName.LATEST_HOLDINGS, CapabilityName.EQUITY_ISIN],
        PRODUCTION_USES,
        TEST_SCOPE,
        AS_OF,
    )

    assert decision.status == OperationalStatus.BLOCKED
    assert any("does not exactly match" in reason for reason in decision.reasons)


def test_eligibility_decision_does_not_activate_source():
    payload = _registry_payload()
    payload["sources"][0]["operational_status"] = "NOT_ENABLED"
    registry = _test_only_grant(payload)
    decision = evaluate_eligibility(
        registry,
        "ppfas-ppfcf-portfolio",
        [CapabilityName.LATEST_HOLDINGS, CapabilityName.EQUITY_ISIN],
        PRODUCTION_USES,
        TEST_SCOPE,
        AS_OF,
    )

    assert decision.status == OperationalStatus.PRODUCTION_ENABLED
    assert "does not change" in decision.reasons[0]
    assert (
        next(
            source
            for source in registry.sources
            if source.source_id == "ppfas-ppfcf-portfolio"
        ).operational_status
        == OperationalStatus.NOT_ENABLED
    )


def test_pilot_eligibility_requires_explicit_pilot_permissions():
    payload = _registry_payload()
    registry = _test_only_grant(payload)
    decision = evaluate_eligibility(
        registry,
        "ppfas-ppfcf-portfolio",
        [CapabilityName.LATEST_HOLDINGS],
        [PermissionUse.ACCESS, PermissionUse.DOWNLOAD],
        TEST_SCOPE,
        AS_OF,
        requested_status=OperationalStatus.PILOT_ONLY,
    )

    assert decision.status == OperationalStatus.PILOT_ONLY
    assert decision.reasons
    assert (
        next(
            source
            for source in registry.sources
            if source.source_id == "ppfas-ppfcf-portfolio"
        ).operational_status
        == OperationalStatus.NOT_ENABLED
    )


def test_seeded_unknown_rights_block_pilot_eligibility():
    registry = load_registry()
    decision = evaluate_eligibility(
        registry,
        "ppfas-ppfcf-portfolio",
        [CapabilityName.LATEST_HOLDINGS],
        [PermissionUse.ACCESS],
        "limited-pilot",
        AS_OF,
        requested_status=OperationalStatus.PILOT_ONLY,
    )

    assert decision.status == OperationalStatus.BLOCKED
    assert any("ACCESS is UNKNOWN" in reason for reason in decision.reasons)


def test_vendor_claim_cannot_verify_sample_capability():
    payload = _registry_payload()
    payload["evidence"].append(
        {
            "evidence_id": "ppfas-vendor-claim-test",
            "source_id": "ppfas-ppfcf-portfolio",
            "evidence_type": EvidenceType.VENDOR_CLAIM.value,
            "claim": "Test vendor claim.",
            "evidence_url": "https://amc.ppfas.com/",
            "checked_at": AS_OF.isoformat(),
            "verification_notes": "Test-only evidence.",
        }
    )
    payload["sources"][0]["capabilities"]["latest_holdings"] = {
        "value": "YES",
        "evidence_ids": ["ppfas-vendor-claim-test"],
    }

    with pytest.raises(ValidationError, match="Vendor claims cannot support"):
        Registry.model_validate(payload)


def test_test_result_cannot_grant_data_rights():
    payload = _registry_payload()
    right = payload["rights"]["ppfas-ppfcf-portfolio"]["COMMERCIAL_USE"]
    right.update(
        status=PermissionStatus.ALLOWED_WITH_SCOPE.value,
        scope=TEST_SCOPE,
        evidence_id="ppfas-import-regression",
    )

    with pytest.raises(ValidationError, match="Allowed permissions require"):
        Registry.model_validate(payload)


def test_seeded_partial_disclosures_retain_their_limitations():
    registry = load_registry()
    sources = {source.source_id: source for source in registry.sources}
    ppfas = sources["ppfas-ppfcf-portfolio"]
    nippon = sources["nippon-flexicap-portfolio"]

    assert ppfas.capabilities.latest_holdings.value == CapabilityValue.YES
    assert ppfas.capabilities.equity_isin.value == CapabilityValue.YES
    assert ppfas.capabilities.debt_isin.value == CapabilityValue.YES
    assert ppfas.capabilities.latest_nav.value == CapabilityValue.UNKNOWN
    assert "Five NAV weights" in ppfas.notes
    assert nippon.capabilities.latest_holdings.value == CapabilityValue.YES
    assert nippon.capabilities.equity_isin.value == CapabilityValue.NO
    assert nippon.capabilities.quantity.value == CapabilityValue.NO
    assert nippon.capabilities.market_value.value == CapabilityValue.NO
    assert "PARTIAL_DISCLOSURE" in nippon.notes
    assert all(
        source.operational_status != OperationalStatus.PRODUCTION_ENABLED
        for source in registry.sources
    )


def test_amfi_terms_are_not_commercial_permission():
    registry = load_registry()
    amfi_rights = {
        right.intended_use: right
        for right in registry.rights
        if right.source_id == "amfi-nav-reference"
    }

    assert amfi_rights[PermissionUse.ACCESS].status == PermissionStatus.RESTRICTED
    assert (
        amfi_rights[PermissionUse.HISTORICAL_STORAGE].status
        == PermissionStatus.WRITTEN_APPROVAL_REQUIRED
    )
    assert (
        amfi_rights[PermissionUse.DERIVED_DISPLAY].status
        == PermissionStatus.WRITTEN_APPROVAL_REQUIRED
    )
    assert (
        amfi_rights[PermissionUse.COMMERCIAL_USE].status
        == PermissionStatus.WRITTEN_APPROVAL_REQUIRED
    )


def test_documented_route_is_not_treated_as_verified_technical_access():
    registry = load_registry()
    decision = evaluate_eligibility(
        registry,
        "mfapi-nav-api",
        [CapabilityName.LATEST_NAV],
        [
            PermissionUse.ACCESS,
            PermissionUse.COMMERCIAL_USE,
        ],
        TEST_SCOPE,
        AS_OF,
    )

    assert decision.status == OperationalStatus.BLOCKED
    assert any("DOCUMENTED" in reason for reason in decision.reasons)
