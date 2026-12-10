"""Static source registry and data-rights eligibility checks."""

from fundlens.sources.registry import (
    CapabilityName,
    CapabilityValue,
    EligibilityDecision,
    EvidenceType,
    OperationalStatus,
    PermissionStatus,
    PermissionUse,
    Registry,
    TechnicalStatus,
    evaluate_eligibility,
    load_registry,
)

__all__ = [
    "CapabilityName",
    "CapabilityValue",
    "EligibilityDecision",
    "EvidenceType",
    "OperationalStatus",
    "PermissionStatus",
    "PermissionUse",
    "Registry",
    "TechnicalStatus",
    "evaluate_eligibility",
    "load_registry",
]
