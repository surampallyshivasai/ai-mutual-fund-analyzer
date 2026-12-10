import json
from datetime import date
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, model_validator


REGISTRY_PATH = Path(__file__).with_name("registry.json")
DEFAULT_EVIDENCE_MAX_AGE_DAYS = 90


class RegistryModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OrganizationType(str, Enum):
    AMC = "AMC"
    VENDOR = "VENDOR"
    INDEX_PROVIDER = "INDEX_PROVIDER"


class TechnicalStatus(str, Enum):
    UNVERIFIED = "UNVERIFIED"
    DOCUMENTED = "DOCUMENTED"
    ROUTE_VERIFIED = "ROUTE_VERIFIED"
    SAMPLE_VERIFIED = "SAMPLE_VERIFIED"
    BLOCKED = "BLOCKED"


class OperationalStatus(str, Enum):
    NOT_ENABLED = "NOT_ENABLED"
    PILOT_ONLY = "PILOT_ONLY"
    PRODUCTION_ENABLED = "PRODUCTION_ENABLED"
    BLOCKED = "BLOCKED"
    RETIRED = "RETIRED"


class EvidenceType(str, Enum):
    FIRST_PARTY_PAGE = "FIRST_PARTY_PAGE"
    FIRST_PARTY_SAMPLE = "FIRST_PARTY_SAMPLE"
    VENDOR_CLAIM = "VENDOR_CLAIM"
    CONTRACT = "CONTRACT"
    USER_PROVIDED = "USER_PROVIDED"
    TEST_RESULT = "TEST_RESULT"


class CapabilityValue(str, Enum):
    YES = "YES"
    NO = "NO"
    UNKNOWN = "UNKNOWN"


class CapabilityName(str, Enum):
    SCHEME_METADATA = "scheme_metadata"
    LATEST_NAV = "latest_nav"
    HISTORICAL_NAV = "historical_nav"
    LATEST_HOLDINGS = "latest_holdings"
    HISTORICAL_HOLDINGS = "historical_holdings"
    EQUITY_ISIN = "equity_isin"
    DEBT_ISIN = "debt_isin"
    QUANTITY = "quantity"
    MARKET_VALUE = "market_value"
    PORTFOLIO_WEIGHT = "portfolio_weight"
    FOREIGN_HOLDINGS = "foreign_holdings"
    DERIVATIVES = "derivatives"
    CASH_AND_RECEIVABLES = "cash_and_receivables"
    AGGREGATE_POSITIONS = "aggregate_positions"
    PLAN_OPTION_IDENTIFICATION = "plan_option_identification"


class PermissionUse(str, Enum):
    ACCESS = "ACCESS"
    DOWNLOAD = "DOWNLOAD"
    HISTORICAL_STORAGE = "HISTORICAL_STORAGE"
    INTERNAL_ANALYSIS = "INTERNAL_ANALYSIS"
    DERIVED_DISPLAY = "DERIVED_DISPLAY"
    RAW_REDISTRIBUTION = "RAW_REDISTRIBUTION"
    COMMERCIAL_USE = "COMMERCIAL_USE"


class PermissionStatus(str, Enum):
    UNKNOWN = "UNKNOWN"
    ALLOWED_WITH_SCOPE = "ALLOWED_WITH_SCOPE"
    RESTRICTED = "RESTRICTED"
    WRITTEN_APPROVAL_REQUIRED = "WRITTEN_APPROVAL_REQUIRED"
    EXPIRED = "EXPIRED"


class AccessMethod(str, Enum):
    DIRECT_DOWNLOAD = "DIRECT_DOWNLOAD"
    WEB_PAGE = "WEB_PAGE"
    API = "API"
    FTP = "FTP"
    DESKTOP_APP = "DESKTOP_APP"
    UNKNOWN = "UNKNOWN"


class SourceFormat(str, Enum):
    XLSX = "XLSX"
    XLS = "XLS"
    CSV = "CSV"
    TXT = "TXT"
    JSON = "JSON"
    PDF = "PDF"
    HTML = "HTML"


class CapabilityAssessment(RegistryModel):
    value: CapabilityValue = CapabilityValue.UNKNOWN
    evidence_ids: list[str] = Field(default_factory=list)


class Capabilities(RegistryModel):
    scheme_metadata: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    latest_nav: CapabilityAssessment = Field(default_factory=CapabilityAssessment)
    historical_nav: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    latest_holdings: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    historical_holdings: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    equity_isin: CapabilityAssessment = Field(default_factory=CapabilityAssessment)
    debt_isin: CapabilityAssessment = Field(default_factory=CapabilityAssessment)
    quantity: CapabilityAssessment = Field(default_factory=CapabilityAssessment)
    market_value: CapabilityAssessment = Field(default_factory=CapabilityAssessment)
    portfolio_weight: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    foreign_holdings: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    derivatives: CapabilityAssessment = Field(default_factory=CapabilityAssessment)
    cash_and_receivables: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    aggregate_positions: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )
    plan_option_identification: CapabilityAssessment = Field(
        default_factory=CapabilityAssessment
    )


class Organization(RegistryModel):
    organization_id: str
    name: str
    organization_type: OrganizationType
    official_domains: list[str]


class Source(RegistryModel):
    source_id: str
    organization_id: str
    source_name: str
    source_type: str
    official_url: AnyHttpUrl
    data_categories: list[str]
    supported_formats: list[SourceFormat]
    access_method: AccessMethod
    authentication_required: bool | None
    reporting_frequency: str
    historical_availability: bool | None
    technical_status: TechnicalStatus
    operational_status: OperationalStatus
    last_verified_at: date | None
    capabilities: Capabilities = Field(default_factory=Capabilities)
    notes: str


class Evidence(RegistryModel):
    evidence_id: str
    source_id: str
    evidence_type: EvidenceType
    claim: str
    evidence_url: AnyHttpUrl
    checked_at: date
    reporting_date: date | None = None
    sample_sha256: str | None = None
    verification_notes: str

    @model_validator(mode="after")
    def validate_sample_hash(self) -> "Evidence":
        if self.sample_sha256 is not None:
            if len(self.sample_sha256) != 64 or any(
                character not in "0123456789abcdefABCDEF"
                for character in self.sample_sha256
            ):
                raise ValueError("sample_sha256 must be a 64-character SHA-256.")
            if self.evidence_type not in {
                EvidenceType.FIRST_PARTY_SAMPLE,
                EvidenceType.TEST_RESULT,
            }:
                raise ValueError(
                    "sample_sha256 is only valid for sample or test evidence."
                )
        return self


class RightRecord(RegistryModel):
    source_id: str
    intended_use: PermissionUse
    status: PermissionStatus
    scope: str | None = None
    evidence_id: str | None = None
    effective_date: date | None = None
    expiry_date: date | None = None
    approval_reference: str | None = None
    notes: str = ""

    @model_validator(mode="after")
    def validate_dates_and_scope(self) -> "RightRecord":
        if (
            self.effective_date is not None
            and self.expiry_date is not None
            and self.expiry_date < self.effective_date
        ):
            raise ValueError("expiry_date cannot precede effective_date.")
        if self.status == PermissionStatus.ALLOWED_WITH_SCOPE:
            if not self.scope or not self.scope.strip():
                raise ValueError("ALLOWED_WITH_SCOPE requires a non-empty scope.")
            if not self.evidence_id:
                raise ValueError(
                    "ALLOWED_WITH_SCOPE requires supporting evidence."
                )
        return self


_SAMPLE_EVIDENCE_CAPABILITIES = {
    CapabilityName.LATEST_HOLDINGS.value,
    CapabilityName.HISTORICAL_HOLDINGS.value,
    CapabilityName.EQUITY_ISIN.value,
    CapabilityName.DEBT_ISIN.value,
    CapabilityName.QUANTITY.value,
    CapabilityName.MARKET_VALUE.value,
    CapabilityName.PORTFOLIO_WEIGHT.value,
    CapabilityName.FOREIGN_HOLDINGS.value,
    CapabilityName.DERIVATIVES.value,
    CapabilityName.CASH_AND_RECEIVABLES.value,
    CapabilityName.AGGREGATE_POSITIONS.value,
    CapabilityName.PLAN_OPTION_IDENTIFICATION.value,
}
_SAMPLE_EVIDENCE_TYPES = {
    EvidenceType.FIRST_PARTY_SAMPLE,
    EvidenceType.TEST_RESULT,
}
_RIGHTS_EVIDENCE_TYPES = {
    EvidenceType.FIRST_PARTY_PAGE,
    EvidenceType.CONTRACT,
    EvidenceType.USER_PROVIDED,
}
_ALL_PERMISSION_USES = {use.value for use in PermissionUse}


class Registry(RegistryModel):
    organizations: list[Organization]
    sources: list[Source]
    evidence: list[Evidence]
    rights: list[RightRecord]

    @model_validator(mode="before")
    @classmethod
    def expand_rights_matrix(cls, value: Any) -> Any:
        if not isinstance(value, dict) or not isinstance(value.get("rights"), dict):
            return value

        expanded_rights = []
        for source_id, uses in value["rights"].items():
            for intended_use, assessment in uses.items():
                expanded_rights.append(
                    {
                        "source_id": source_id,
                        "intended_use": intended_use,
                        **assessment,
                    }
                )
        return {**value, "rights": expanded_rights}

    @model_validator(mode="after")
    def validate_registry_references(self) -> "Registry":
        self._ensure_unique(
            (item.organization_id for item in self.organizations),
            "organization_id",
        )
        self._ensure_unique((item.source_id for item in self.sources), "source_id")
        self._ensure_unique((item.evidence_id for item in self.evidence), "evidence_id")

        organizations = {
            item.organization_id: item for item in self.organizations
        }
        sources = {item.source_id: item for item in self.sources}
        evidence = {item.evidence_id: item for item in self.evidence}
        for source in self.sources:
            organization = organizations.get(source.organization_id)
            if organization is None:
                raise ValueError(
                    f"Source {source.source_id!r} references a missing organization."
                )
            host = source.official_url.host.lower()
            if not any(
                host == domain.lower()
                or host.endswith(f".{domain.lower()}")
                for domain in organization.official_domains
            ):
                raise ValueError(
                    f"Source URL host {host!r} is outside organization "
                    f"{organization.organization_id!r}'s official domains."
                )

        for source in self.sources:
            source_evidence = [
                item for item in self.evidence if item.source_id == source.source_id
            ]
            if source.technical_status != TechnicalStatus.UNVERIFIED:
                if source.last_verified_at is None:
                    raise ValueError(
                        f"Technical status for {source.source_id!r} requires "
                        "last_verified_at."
                    )
                if source.technical_status == TechnicalStatus.SAMPLE_VERIFIED:
                    required_types = _SAMPLE_EVIDENCE_TYPES
                elif source.technical_status == TechnicalStatus.BLOCKED:
                    required_types = {
                        EvidenceType.FIRST_PARTY_PAGE,
                        EvidenceType.FIRST_PARTY_SAMPLE,
                        EvidenceType.TEST_RESULT,
                    }
                else:
                    required_types = {
                        EvidenceType.FIRST_PARTY_PAGE,
                        EvidenceType.FIRST_PARTY_SAMPLE,
                        EvidenceType.TEST_RESULT,
                    }
                if not any(
                    item.evidence_type in required_types
                    for item in source_evidence
                ):
                    raise ValueError(
                        f"Technical status for {source.source_id!r} lacks "
                        "appropriate evidence."
                    )

        for item in self.evidence:
            if item.source_id not in sources:
                raise ValueError(
                    f"Evidence {item.evidence_id!r} references a missing source."
                )

        for source in self.sources:
            for capability_name in CapabilityName:
                assessment = getattr(source.capabilities, capability_name.value)
                if assessment.value == CapabilityValue.UNKNOWN:
                    continue
                if not assessment.evidence_ids:
                    raise ValueError(
                        f"Verified capability {capability_name.value!r} on "
                        f"{source.source_id!r} requires evidence."
                    )

                supporting = []
                for evidence_id in assessment.evidence_ids:
                    item = evidence.get(evidence_id)
                    if item is None or item.source_id != source.source_id:
                        raise ValueError(
                            f"Capability {capability_name.value!r} on "
                            f"{source.source_id!r} references invalid evidence "
                            f"{evidence_id!r}."
                        )
                    if item.evidence_type == EvidenceType.VENDOR_CLAIM:
                        raise ValueError(
                            "Vendor claims cannot support verified capabilities."
                        )
                    supporting.append(item)

                if (
                    assessment.value == CapabilityValue.YES
                    and capability_name.value in _SAMPLE_EVIDENCE_CAPABILITIES
                    and not any(
                        item.evidence_type in _SAMPLE_EVIDENCE_TYPES
                        for item in supporting
                    )
                ):
                    raise ValueError(
                        f"Capability {capability_name.value!r} on "
                        f"{source.source_id!r} requires sample or test evidence."
                    )

        seen_permissions = set()
        permissions_by_source: dict[str, set[str]] = {
            source_id: set() for source_id in sources
        }
        for right in self.rights:
            if right.source_id not in sources:
                raise ValueError(
                    f"Rights record references missing source {right.source_id!r}."
                )
            permission_key = (right.source_id, right.intended_use.value)
            if permission_key in seen_permissions:
                raise ValueError(
                    f"Duplicate rights record for {right.source_id!r} and "
                    f"{right.intended_use.value!r}."
                )
            seen_permissions.add(permission_key)
            permissions_by_source[right.source_id].add(right.intended_use.value)

            if right.evidence_id is not None:
                item = evidence.get(right.evidence_id)
                if item is None or item.source_id != right.source_id:
                    raise ValueError(
                        f"Rights record for {right.source_id!r} references "
                        f"invalid evidence {right.evidence_id!r}."
                    )
                if (
                    right.status == PermissionStatus.ALLOWED_WITH_SCOPE
                    and item.evidence_type not in _RIGHTS_EVIDENCE_TYPES
                ):
                    raise ValueError(
                        "Allowed permissions require terms, contract, or "
                        "user-provided permission evidence."
                    )

        for source_id, uses in permissions_by_source.items():
            missing_uses = _ALL_PERMISSION_USES - uses
            if missing_uses:
                raise ValueError(
                    f"Source {source_id!r} is missing rights records for "
                    f"{', '.join(sorted(missing_uses))}."
                )
        return self

    @staticmethod
    def _ensure_unique(values, field_name: str) -> None:
        values = list(values)
        if len(values) != len(set(values)):
            raise ValueError(f"Duplicate {field_name} values are not allowed.")


class EligibilityDecision(RegistryModel):
    source_id: str
    status: OperationalStatus
    reasons: list[str]


def load_registry(path: Path | str = REGISTRY_PATH) -> Registry:
    """Load and validate the offline JSON registry."""
    registry_path = Path(path)
    with registry_path.open(encoding="utf-8") as registry_file:
        data = json.load(registry_file)
    return Registry.model_validate(data)


def evaluate_eligibility(
    registry: Registry,
    source_id: str,
    required_capabilities: Sequence[CapabilityName],
    required_uses: Sequence[PermissionUse],
    intended_scope: str,
    as_of: date,
    requested_status: OperationalStatus = OperationalStatus.PRODUCTION_ENABLED,
    max_evidence_age_days: int = DEFAULT_EVIDENCE_MAX_AGE_DAYS,
) -> EligibilityDecision:
    """Return a fail-closed eligibility decision without changing the registry."""
    if requested_status not in {
        OperationalStatus.PRODUCTION_ENABLED,
        OperationalStatus.PILOT_ONLY,
    }:
        raise ValueError("requested_status must be PILOT_ONLY or PRODUCTION_ENABLED.")
    if not required_capabilities:
        raise ValueError("At least one required capability is necessary.")
    if not intended_scope.strip():
        raise ValueError("intended_scope must be non-empty.")
    if not required_uses:
        raise ValueError("At least one applicable permission use is required.")
    if max_evidence_age_days < 0:
        raise ValueError("max_evidence_age_days cannot be negative.")

    source = next(
        (item for item in registry.sources if item.source_id == source_id),
        None,
    )
    if source is None:
        raise KeyError(f"Unknown source_id: {source_id}")

    evidence = {item.evidence_id: item for item in registry.evidence}
    rights = {
        item.intended_use: item
        for item in registry.rights
        if item.source_id == source_id
    }
    reasons: list[str] = []

    if source.operational_status in {
        OperationalStatus.BLOCKED,
        OperationalStatus.RETIRED,
    }:
        reasons.append(
            f"Source operational status is {source.operational_status.value}."
        )
    if source.technical_status not in {
        TechnicalStatus.ROUTE_VERIFIED,
        TechnicalStatus.SAMPLE_VERIFIED,
    }:
        reasons.append(
            f"Technical status {source.technical_status.value} does not verify "
            "an accessible source route."
        )
    if source.last_verified_at is None or not _is_current(
        source.last_verified_at,
        as_of,
        max_evidence_age_days,
    ):
        reasons.append("Source route verification is missing, future-dated, or stale.")

    technical_evidence = [
        item
        for item in registry.evidence
        if item.source_id == source_id
        and item.evidence_type
        in {
            EvidenceType.FIRST_PARTY_PAGE,
            EvidenceType.FIRST_PARTY_SAMPLE,
            EvidenceType.TEST_RESULT,
        }
    ]
    if not any(
        _is_current(item.checked_at, as_of, max_evidence_age_days)
        for item in technical_evidence
    ):
        reasons.append("No current first-party or test evidence verifies the route.")
    if source.technical_status == TechnicalStatus.SAMPLE_VERIFIED and not any(
        item.evidence_type in _SAMPLE_EVIDENCE_TYPES
        and _is_current(item.checked_at, as_of, max_evidence_age_days)
        for item in technical_evidence
    ):
        reasons.append("Sample verification lacks current sample or test evidence.")

    for capability_name in dict.fromkeys(required_capabilities):
        assessment = getattr(source.capabilities, capability_name.value)
        if assessment.value != CapabilityValue.YES:
            reasons.append(
                f"Required capability {capability_name.value} is "
                f"{assessment.value.value}, not verified YES."
            )
            continue
        supporting = [
            evidence[item_id]
            for item_id in assessment.evidence_ids
            if item_id in evidence
        ]
        if not any(
            _is_current(item.checked_at, as_of, max_evidence_age_days)
            for item in supporting
        ):
            reasons.append(
                f"Evidence for capability {capability_name.value} is missing or stale."
            )
        if (
            capability_name.value in _SAMPLE_EVIDENCE_CAPABILITIES
            and not any(
                item.evidence_type in _SAMPLE_EVIDENCE_TYPES
                and _is_current(item.checked_at, as_of, max_evidence_age_days)
                for item in supporting
            )
        ):
            reasons.append(
                f"Capability {capability_name.value} lacks current sample evidence."
            )

    requested_permissions = list(dict.fromkeys(required_uses))
    if (
        requested_status == OperationalStatus.PRODUCTION_ENABLED
        and PermissionUse.COMMERCIAL_USE not in requested_permissions
    ):
        reasons.append(
            "Production eligibility requires an explicit COMMERCIAL_USE permission."
        )

    for intended_use in requested_permissions:
        right = rights.get(intended_use)
        if right is None:
            reasons.append(f"Permission {intended_use.value} is missing.")
            continue
        if right.status == PermissionStatus.EXPIRED:
            reasons.append(f"Permission {intended_use.value} is EXPIRED.")
            continue
        if right.status != PermissionStatus.ALLOWED_WITH_SCOPE:
            reasons.append(
                f"Permission {intended_use.value} is {right.status.value}, "
                "not ALLOWED_WITH_SCOPE."
            )
            continue
        if _normalize_scope(right.scope) != _normalize_scope(intended_scope):
            reasons.append(
                f"Permission scope for {intended_use.value} does not exactly "
                "match the intended product scope."
            )
        if right.effective_date is not None and right.effective_date > as_of:
            reasons.append(f"Permission {intended_use.value} is not yet effective.")
        if (
            right.expiry_date is not None and right.expiry_date < as_of
        ):
            reasons.append(f"Permission {intended_use.value} is expired.")
        if right.evidence_id is None:
            reasons.append(
                f"Permission {intended_use.value} has no supporting evidence."
            )
            continue
        permission_evidence = evidence[right.evidence_id]
        if not _is_current(
            permission_evidence.checked_at,
            as_of,
            max_evidence_age_days,
        ):
            reasons.append(
                f"Evidence for permission {intended_use.value} is missing or stale."
            )

    if reasons:
        return EligibilityDecision(
            source_id=source_id,
            status=OperationalStatus.BLOCKED,
            reasons=reasons,
        )
    return EligibilityDecision(
        source_id=source_id,
        status=requested_status,
        reasons=[
            "Eligibility checks pass. This decision does not change the "
            "source's recorded operational_status."
        ],
    )


def _is_current(checked_at: date, as_of: date, max_age_days: int) -> bool:
    age_days = (as_of - checked_at).days
    return 0 <= age_days <= max_age_days


def _normalize_scope(scope: str | None) -> str:
    return " ".join((scope or "").split()).casefold()
