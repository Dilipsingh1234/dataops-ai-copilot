"""Deterministic quality findings for in-memory records and validator outcomes."""

import json
from collections import Counter
from decimal import Decimal, InvalidOperation


RULES = {
    "loaded.required_values": {"version": "1", "scope": "loaded_business_data"},
    "loaded.duplicate_ids": {"version": "1", "scope": "loaded_business_data"},
    "loaded.foreign_keys": {"version": "1", "scope": "loaded_business_data"},
    "loaded.nonnegative_amounts": {"version": "1", "scope": "loaded_business_data"},
    "loaded.order_arithmetic": {"version": "1", "scope": "loaded_business_data"},
    "loaded.store_tax_rate": {"version": "1", "scope": "loaded_business_data"},
    "synthetic.validator": {"version": "1", "scope": "incoming_synthetic_batch"},
    "ledger.batch_counts": {"version": "1", "scope": "committed_batch_ledger"},
}
MAX_EXAMPLES = 5
OUTCOMES = {"pass", "fail", "warning", "not_applicable", "error"}


def finding(rule_id, source, outcome, affected_count, examples=(), *, complete=True, limitations=()):
    """Build and validate one bounded, JSON-compatible finding."""
    rule = RULES[rule_id]
    if (outcome not in OUTCOMES or not isinstance(source, dict) or source.get("kind") != rule["scope"]
            or type(complete) is not bool or (affected_count is not None
                and (type(affected_count) is not int or affected_count < 0))):
        raise ValueError("Invalid finding")
    if outcome == "fail" and affected_count == 0:
        raise ValueError("Failure cannot have zero affected records")
    if outcome == "pass" and (affected_count != 0 or not complete):
        raise ValueError("Passing findings must be complete with zero violations")
    if outcome in {"error", "not_applicable"} and affected_count is not None:
        raise ValueError("Unmeasured outcomes require a null count")
    if outcome == "error" and complete:
        raise ValueError("Errors cannot be complete")
    ordered = sorted(examples, key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
    result = {"rule_id": rule_id, "rule_version": rule["version"], "source": dict(source),
              "outcome": outcome, "affected_count": affected_count, "examples": ordered[:MAX_EXAMPLES],
              "evidence_complete": complete, "limitations": list(limitations)}
    json.dumps(result, allow_nan=False)
    return result


def summarize(source, findings, requested_rules):
    """Derive audit completion and assessment without hiding known failures."""
    if not requested_rules or len(requested_rules) != len(set(requested_rules)):
        raise ValueError("Invalid requested rules")
    if any(rule_id not in RULES or RULES[rule_id]["scope"] != source.get("kind") for rule_id in requested_rules):
        raise ValueError("Rule does not apply to scope")
    ids = [item["rule_id"] for item in findings]
    if len(ids) != len(set(ids)) or any(rule_id not in requested_rules for rule_id in ids):
        raise ValueError("Unexpected or duplicate finding")
    for item in findings:
        if item["source"] != source or item != finding(item["rule_id"], source, item["outcome"],
                item["affected_count"], item["examples"], complete=item["evidence_complete"],
                limitations=item["limitations"]) or item["rule_version"] != RULES[item["rule_id"]]["version"]:
            raise ValueError("Invalid rule finding")
    incomplete = len(ids) != len(requested_rules) or any(
        not item["evidence_complete"] or item["outcome"] == "error" for item in findings)
    status = "error" if not findings or all(item["outcome"] == "error" for item in findings) else "partial" if incomplete else "complete"
    failed = any(item["outcome"] == "fail" for item in findings)
    assessed = any(item["outcome"] in {"pass", "warning"} for item in findings)
    assessment = "issues_found" if failed else "inconclusive" if status != "complete" or not assessed else "no_issues_found"
    return {"status": status, "overall_assessment": assessment, "source": dict(source),
            "requested_rules": sorted(requested_rules), "findings": sorted(findings, key=lambda item: item["rule_id"])}


def audit_fixture(rule_id, source, records, *, reference_ids=None):
    """Evaluate one loaded-data rule over supplied in-memory records.

    Each record has a stable `id` and the fields needed for that rule. Foreign-key
    fixtures provide `reference_id` and an explicit set of known reference IDs.
    """
    if RULES[rule_id]["scope"] != "loaded_business_data":
        raise ValueError("Rule requires a different source")
    if not records:
        return finding(rule_id, source, "not_applicable", None)
    if rule_id == "loaded.foreign_keys" and reference_ids is None:
        return finding(rule_id, source, "error", None, complete=False, limitations=["Reference population unavailable."])
    violations = []
    counts = Counter(str(record.get("id")) for record in records if record.get("id") is not None)
    for record in records:
        identifier = str(record.get("id")) if record.get("id") is not None else None
        if rule_id == "loaded.required_values":
            bad = record.get("value") is None
            observed, expected = record.get("value"), "non-null value"
        elif rule_id == "loaded.duplicate_ids":
            bad = identifier is not None and counts[identifier] > 1
            observed, expected = identifier, "unique identifier"
        elif rule_id == "loaded.foreign_keys":
            observed, expected = record.get("reference_id"), "existing reference"
            bad = observed is not None and observed not in reference_ids
        elif rule_id == "loaded.nonnegative_amounts":
            observed, expected = record.get("amount"), "nonnegative amount"
            bad = observed is not None and observed < 0
        elif rule_id == "loaded.order_arithmetic":
            values = [record.get(field) for field in ("subtotal_cents", "tax_paid_cents", "order_total_cents")]
            observed = values[2]
            expected = values[0] + values[1] if all(value is not None for value in values[:2]) else None
            bad = observed is not None and expected is not None and observed != expected
        else:
            observed = record.get("tax_rate")
            expected = "between 0 and 1 inclusive"
            try:
                rate = Decimal(str(observed)) if observed is not None else None
                bad = rate is not None and (not rate.is_finite() or not Decimal(0) <= rate <= Decimal(1))
            except InvalidOperation:
                bad = True
        if bad:
            violations.append({"id": identifier, "observed": str(observed) if isinstance(observed, Decimal) else observed,
                               "expected": expected})
    return finding(rule_id, source, "fail" if violations else "pass", len(violations), violations)


def synthetic_validation_finding(source, outcome):
    """Represent a validator result without claiming a measured defect count."""
    if outcome == "valid":
        return finding("synthetic.validator", source, "pass", 0)
    if outcome == "invalid":
        return finding("synthetic.validator", source, "fail", None, complete=False,
                       limitations=["Validation stopped at the first error; remaining checks were not assessed."])
    if outcome == "unavailable":
        return finding("synthetic.validator", source, "error", None, complete=False,
                       limitations=["Validation was unavailable."])
    raise ValueError("Unknown validator outcome")
