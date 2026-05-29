"""
Evidence sufficiency rules.

Design: rules are implemented as a list of callable validators.
Each validator receives the claim and its evidence list and returns
a list of violation strings. An empty list means the rule passes.

This is intentionally extensible: add a new function and append it to
EVIDENCE_RULES to enforce a new policy without touching existing code.
"""

from typing import List
from app.models import Claim, Evidence, ClaimStatus


# ---------------------------------------------------------------------------
# Individual rule functions
# ---------------------------------------------------------------------------

def rule_at_least_one_evidence(claim: Claim, evidence_list: List[Evidence]) -> List[str]:
    """Every claim must have at least one piece of evidence."""
    active = [e for e in evidence_list if not e.is_deleted]
    if len(active) == 0:
        return ["At least one evidence file must be attached before submission."]
    return []


def rule_receipt_for_large_claims(claim: Claim, evidence_list: List[Evidence]) -> List[str]:
    """
    Claims over $100 require a receipt or invoice.
    Accepted MIME types: application/pdf, image/jpeg, image/png, image/gif,
    image/webp (common receipt/invoice formats).
    """
    if claim.amount <= 100:
        return []
    active = [e for e in evidence_list if not e.is_deleted]
    receipt_types = {
        "application/pdf",
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
    }
    has_receipt = any(e.mime_type in receipt_types for e in active)
    if not has_receipt:
        return [
            f"Claims over $100 require a receipt or invoice "
            f"(PDF or image). Current amount: ${claim.amount:.2f}."
        ]
    return []


def rule_travel_requires_receipt(claim: Claim, evidence_list: List[Evidence]) -> List[str]:
    """Travel reimbursements (purpose contains 'travel') require a receipt."""
    if "travel" not in claim.purpose.lower():
        return []
    active = [e for e in evidence_list if not e.is_deleted]
    receipt_types = {"application/pdf", "image/jpeg", "image/png", "image/gif", "image/webp"}
    has_receipt = any(e.mime_type in receipt_types for e in active)
    if not has_receipt:
        return ["Travel reimbursements require a receipt (PDF or image)."]
    return []


def rule_meal_requires_invoice(claim: Claim, evidence_list: List[Evidence]) -> List[str]:
    """Meal reimbursements (purpose contains 'meal') require an invoice (PDF)."""
    if "meal" not in claim.purpose.lower():
        return []
    active = [e for e in evidence_list if not e.is_deleted]
    has_invoice = any(e.mime_type == "application/pdf" for e in active)
    if not has_invoice:
        return ["Meal reimbursements require an invoice (PDF)."]
    return []


# ---------------------------------------------------------------------------
# Rule registry — add new rules here
# ---------------------------------------------------------------------------

EVIDENCE_RULES = [
    rule_at_least_one_evidence,
    rule_receipt_for_large_claims,
    rule_travel_requires_receipt,
    rule_meal_requires_invoice,
]


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check_evidence_sufficiency(claim: Claim, evidence_list: List[Evidence]) -> List[str]:
    """
    Run all evidence sufficiency rules against the claim.
    Returns a list of violation messages. Empty list = sufficient.
    """
    violations: List[str] = []
    for rule in EVIDENCE_RULES:
        violations.extend(rule(claim, evidence_list))
    return violations
