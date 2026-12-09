"""Verification of an extraction, and the decision: register, review, or reject.

Each check produces ``Finding``s. Severity decides the route:

* BLOCK  - never register (a duplicate invoice). A person must look at it.
* REVIEW - register only after a person confirms or corrects it.
* INFO   - recorded for the audit trail, does not stop registration.

An invoice is registered automatically only when there is no BLOCK and no REVIEW.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from . import normalize as nz
from .extractor import Extraction

TAX_RATES = {"T10": 0.10, "T08": 0.08}

BLOCK, REVIEW, INFO = "BLOCK", "REVIEW", "INFO"


@dataclass
class Finding:
    severity: str
    check: str
    message: str


@dataclass
class Result:
    file: str
    payload: dict | None
    partner: dict | None
    findings: list[Finding] = field(default_factory=list)

    def add(self, severity: str, check: str, message: str) -> None:
        self.findings.append(Finding(severity, check, message))

    @property
    def decision(self) -> str:
        severities = {f.severity for f in self.findings}
        if BLOCK in severities:
            return "REJECTED"
        if REVIEW in severities or self.payload is None:
            return "NEEDS_REVIEW"
        return "AUTO"

    def to_dict(self) -> dict:
        return {
            "file": self.file,
            "decision": self.decision,
            "partner": self.partner,
            "payload": self.payload,
            "findings": [asdict(f) for f in self.findings],
        }


# --------------------------------------------------------------------------- partner


def match_partner(ext: Extraction, partners: list[dict], result: Result) -> dict | None:
    """Match by registration number first (unique, printed by law), then by name.

    Both must agree. A name match with a different registration number is the
    pattern of a look-alike supplier, so it goes to review instead of being trusted.
    """
    reg = nz.normalize_registration_no(ext.supplier_registration_no)
    by_reg = next((p for p in partners if p["registration_no"] == reg), None) if reg else None

    core = nz.normalize_company_name(ext.supplier_name)
    by_name = None
    for p in partners:
        names = [p["name"], *p.get("aliases", [])]
        if any(nz.normalize_company_name(n) == core for n in names):
            by_name = p
            break

    if by_reg and by_name and by_reg["partner_code"] != by_name["partner_code"]:
        result.add(REVIEW, "partner", f"registration no {reg} belongs to {by_reg['name']} but the printed name "
                   f"'{ext.supplier_name}' matches {by_name['name']}")
        return None
    if by_reg and by_name:
        return {"partner_code": by_reg["partner_code"], "name": by_reg["name"], "matched_by": "registration_no+name"}
    if by_reg:
        result.add(REVIEW, "partner", f"registration no {reg} belongs to {by_reg['name']} but the printed name "
                   f"'{ext.supplier_name}' is not one of its names in the master; confirm it is the same supplier")
        return {"partner_code": by_reg["partner_code"], "name": by_reg["name"], "matched_by": "registration_no"}
    if by_name:
        result.add(REVIEW, "partner", f"name matches {by_name['name']} but registration no "
                   f"{reg or '(none)'} does not match the master ({by_name['registration_no']})")
        return None
    result.add(REVIEW, "partner", f"supplier '{ext.supplier_name}' ({reg or 'no registration no'}) is not in the "
               "partner master. Adding a supplier is an accounting decision, not an automatic one")
    return None


# --------------------------------------------------------------------------- payload


def build_payload(ext: Extraction, partner: dict | None, result: Result) -> dict | None:
    """Convert printed strings to API types. Any conversion failure is a REVIEW."""
    try:
        issue = nz.parse_date(ext.issue_date_raw)
        due = nz.parse_date(ext.due_date_raw)
        rows = [(r, nz.parse_tax_rate(r.rate)) for r in ext.tax_breakdown]
        printed_rates = sorted({rate for _, rate in rows if rate is not None})

        lines = []
        for i, line in enumerate(ext.lines):
            rate = nz.parse_tax_rate(line.tax_rate)
            if rate is None:
                if len(printed_rates) != 1:
                    result.add(REVIEW, "tax", f"lines[{i}] has no tax rate and the invoice has rates {printed_rates}")
                    return None
                rate = printed_rates[0]
            unit = (line.unit or "").strip()
            if not unit:
                result.add(REVIEW, "lines", f"lines[{i}] has no unit; the API requires one")
                return None
            amount = nz.parse_amount(line.amount)
            if amount is None:
                result.add(REVIEW, "lines", f"lines[{i}] has no amount")
                return None
            lines.append({
                "description": line.description.strip(),
                "quantity": nz.parse_quantity(line.quantity),
                "unit": unit,
                "unit_price": nz.parse_amount(line.unit_price),
                "amount": amount,
                "tax_code": nz.tax_code_for(rate),
            })

        if issue is None or due is None:
            result.add(REVIEW, "dates", f"no {'issue' if issue is None else 'due'} date printed")
            return None

        tax_total = sum(nz.parse_amount(r.tax_amount) or 0 for r, _ in rows)
        return {
            "partner_code": partner["partner_code"] if partner else None,
            "invoice_number": nz.normalize_invoice_number(ext.invoice_number),
            "issue_date": issue,
            "due_date": due,
            "currency": "JPY",
            "lines": lines,
            "subtotal": nz.parse_amount(ext.subtotal),
            "tax_amount": tax_total,
            "total_amount": nz.parse_amount(ext.total),
        }
    except nz.NormalizeError as exc:
        result.add(REVIEW, "normalize", str(exc))
        return None


# --------------------------------------------------------------------------- arithmetic


def check_arithmetic(ext: Extraction, payload: dict, result: Result) -> None:
    """Recompute everything from the lines, the same way the accounting API does.

    This is the main guard against misreads: a single wrong digit in any line
    breaks at least one of these equations. It catches numbers, not text
    (an invoice number or date misread passes it), which is why other checks exist.
    """
    for i, line in enumerate(payload["lines"]):
        q, p = line["quantity"], line["unit_price"]
        if q is not None and p is not None and q * p != line["amount"]:
            result.add(REVIEW, "arithmetic", f"lines[{i}] {q} x {p} = {q * p}, but the amount read is {line['amount']}")

    subtotal = sum(line["amount"] for line in payload["lines"])
    if payload["subtotal"] is not None and payload["subtotal"] != subtotal:
        result.add(REVIEW, "arithmetic", f"lines add up to {subtotal}, printed subtotal is {payload['subtotal']}")

    by_code: dict[str, int] = {}
    for line in payload["lines"]:
        by_code[line["tax_code"]] = by_code.get(line["tax_code"], 0) + line["amount"]
    expected_tax = {code: math.floor(base * TAX_RATES[code]) for code, base in by_code.items()}

    printed_tax = {}
    for row in ext.tax_breakdown:
        code = nz.tax_code_for(nz.parse_tax_rate(row.rate))
        printed_tax[code] = printed_tax.get(code, 0) + (nz.parse_amount(row.tax_amount) or 0)
        base = nz.parse_amount(row.taxable_amount)
        if base is not None and base != by_code.get(code, 0):
            result.add(REVIEW, "arithmetic", f"{row.rate} taxable base printed {base}, lines give {by_code.get(code, 0)}")
    if printed_tax != expected_tax:
        result.add(REVIEW, "arithmetic", f"tax by code read {printed_tax}, recomputed (rounded down) {expected_tax}")

    expected_total = subtotal + sum(expected_tax.values())
    if payload["total_amount"] != expected_total:
        result.add(REVIEW, "arithmetic", f"total read {payload['total_amount']}, recomputed {expected_total}")
    headline = nz.parse_amount(ext.headline_total)
    if headline is not None and headline != payload["total_amount"]:
        result.add(REVIEW, "arithmetic", f"headline amount {headline} differs from the total {payload['total_amount']}")

    # Keep what we send consistent with what we verified.
    payload["subtotal"] = payload["subtotal"] if payload["subtotal"] is not None else subtotal


# --------------------------------------------------------------------------- other checks


def check_dates(payload: dict, result: Result) -> None:
    if payload["due_date"] < payload["issue_date"]:
        result.add(REVIEW, "dates", f"due date {payload['due_date']} is before issue date {payload['issue_date']}")


def check_annotations(ext: Extraction, result: Result) -> None:
    """Handwriting that changes a payment field is never applied automatically.

    A handwritten change to a due date or bank account is a classic fraud and error
    pattern, and the paper alone cannot say who wrote it (the supplier or our staff).
    """
    for note in ext.annotations:
        if note.affects_field:
            result.add(REVIEW, "handwriting", f"{note.kind} note '{note.text}' ({note.location}) may change "
                       f"{note.affects_field}. Printed value was used; confirm with the supplier")
        else:
            result.add(INFO, "handwriting", f"{note.kind} note '{note.text}' ignored (does not change any field)")


def check_uncertain(ext: Extraction, result: Result) -> None:
    for name in ext.uncertain_fields:
        result.add(REVIEW, "confidence", f"model reported low confidence reading '{name}'")


def check_text_layer(path: Path, ext: Extraction, payload: dict, result: Result) -> None:
    """For PDFs with a text layer, every value read must literally exist in that text.

    The text layer is the document's own digital text, so this comparison is exact
    and costs nothing. It catches misread invoice numbers, which no arithmetic check can.
    """
    if path.suffix.lower() != ".pdf":
        return
    try:
        import pymupdf
    except ImportError:
        return
    text = "".join(page.get_text() for page in pymupdf.open(path))
    if len(text.strip()) < 20:
        result.add(INFO, "text_layer", "PDF has no text layer (scanned); relying on the model only")
        return
    compact = re.sub(r"\s", "", text)
    wanted = {"invoice_number": ext.invoice_number}
    for i, line in enumerate(ext.lines):
        wanted[f"lines[{i}].amount"] = line.amount
    wanted["total"] = ext.total or ""
    missing = [k for k, v in wanted.items() if v and re.sub(r"\s", "", v) not in compact]
    if missing:
        result.add(REVIEW, "text_layer", f"values not found in the PDF text layer: {', '.join(missing)}")
    else:
        result.add(INFO, "text_layer", f"invoice number, {len(ext.lines)} line amounts and total confirmed in the PDF text layer")


def check_duplicate(payload: dict, registered: list[dict], seen_in_batch: dict, result: Result) -> None:
    """Same supplier + same invoice number = the same bill. Never pay it twice.

    Checked against the accounting system and against files earlier in this batch,
    so the duplicate is caught before the API, with a reason a person can read.
    """
    key = (payload["partner_code"], payload["invoice_number"])
    hit = next((r for r in registered
                if (r["partner_code"], nz.normalize_invoice_number(r["invoice_number"])) == key), None)
    if hit:
        result.add(BLOCK, "duplicate", f"{key[1]} from {key[0]} is already registered as {hit['accounting_id']}")
        return
    if key in seen_in_batch:
        result.add(BLOCK, "duplicate", f"{key[1]} from {key[0]} already appears in {seen_in_batch[key]} in this batch")
