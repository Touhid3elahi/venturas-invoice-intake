"""Unit tests for conversion and verification. Run: python -m unittest discover tests"""

import json
import unittest
from pathlib import Path

from intake import checks
from intake import normalize as nz
from intake.extractor import Extraction

ROOT = Path(__file__).resolve().parent.parent
PARTNERS = [
    {"partner_code": "P-1001", "name": "株式会社山田製作所", "aliases": ["ヤマダ製作所", "山田製作所"],
     "registration_no": "T1010001000101"},
    {"partner_code": "P-1003", "name": "東京フーズ株式会社", "aliases": ["東京フーズ"], "registration_no": "T3030003000303"},
]


def load(name: str) -> Extraction:
    return Extraction.model_validate(json.loads((ROOT / "ground_truth" / f"{name}.json").read_text(encoding="utf-8")))


def verify(ext: Extraction) -> checks.Result:
    result = checks.Result(file="t", payload=None, partner=None)
    result.partner = checks.match_partner(ext, PARTNERS, result)
    result.payload = checks.build_payload(ext, result.partner, result)
    if result.payload:
        checks.check_arithmetic(ext, result.payload, result)
    return result


class NormalizeTests(unittest.TestCase):
    def test_dates(self):
        self.assertEqual(nz.parse_date("令和8年2月5日"), "2026-02-05")
        self.assertEqual(nz.parse_date("2026/01/18"), "2026-01-18")
        self.assertEqual(nz.parse_date("２０２６年１月７日"), "2026-01-07")  # full-width digits
        with self.assertRaises(nz.NormalizeError):
            nz.parse_date("2026年2月30日")

    def test_amounts(self):
        self.assertEqual(nz.parse_amount("¥240,900"), 240900)
        self.assertEqual(nz.parse_amount("△30,000"), -30000)
        with self.assertRaises(nz.NormalizeError):
            nz.parse_amount("1,234.5")


class CheckTests(unittest.TestCase):
    def test_clean_invoice_passes(self):
        self.assertEqual(verify(load("invoice_01")).decision, "AUTO")

    def test_misread_digit_is_caught(self):
        ext = load("invoice_01")
        ext.lines[0].amount = "160,000"  # a model misreading 150,000
        self.assertEqual(verify(ext).decision, "NEEDS_REVIEW")

    def test_empty_amount_or_issue_date_is_held_not_a_crash(self):
        ext = load("invoice_01")
        ext.lines[0].amount = ""
        self.assertEqual(verify(ext).decision, "NEEDS_REVIEW")
        ext = load("invoice_01")
        ext.issue_date_raw = ""
        self.assertEqual(verify(ext).decision, "NEEDS_REVIEW")

    def test_mixed_tax_rates(self):
        self.assertEqual(verify(load("invoice_03")).decision, "AUTO")

    def test_katakana_alias_matches_by_name_and_number(self):
        result = verify(load("invoice_06"))
        self.assertEqual(result.partner["partner_code"], "P-1001")

    def test_name_with_wrong_registration_no_is_held(self):
        ext = load("invoice_06")
        ext.supplier_registration_no = "T9999999999999"
        self.assertIsNone(verify(ext).partner)

    def test_registration_no_with_unknown_name_is_held(self):
        ext = load("invoice_06")
        ext.supplier_name = "ヤマダ精密"
        result = verify(ext)
        self.assertEqual(result.decision, "NEEDS_REVIEW")
        self.assertEqual(result.partner["partner_code"], "P-1001")  # kept, so a reviewer can approve it

    def test_duplicate_ignores_width_case_and_spacing(self):
        ext = load("invoice_07")
        ext.invoice_number = "ｙｍ－２０２６ ‐0107"  # full-width, lower case, a space, two dash styles
        result = verify(ext)
        checks.check_duplicate(result.payload, [{"partner_code": "P-1001", "invoice_number": "YM-2026-0107",
                                                 "accounting_id": "ACC-0001"}], {}, result)
        self.assertEqual(result.decision, "REJECTED")

    def test_handwritten_due_date_change_is_held(self):
        result = verify(load("invoice_08"))
        checks.check_annotations(load("invoice_08"), result)
        self.assertEqual(result.decision, "NEEDS_REVIEW")
        self.assertEqual(result.payload["due_date"], "2026-02-25")  # printed value kept

    def test_duplicate_is_blocked(self):
        result = verify(load("invoice_07"))
        checks.check_duplicate(result.payload, [{"partner_code": "P-1001", "invoice_number": "YM-2026-0107",
                                                 "accounting_id": "ACC-0001"}], {}, result)
        self.assertEqual(result.decision, "REJECTED")


if __name__ == "__main__":
    unittest.main()
