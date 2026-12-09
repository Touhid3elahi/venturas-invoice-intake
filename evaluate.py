"""Measure model extraction accuracy against the hand-checked ground truth.

    python evaluate.py                    # every model found in results/extractions/
    python evaluate.py gemini-3.5-flash-lite   # one model

Run python run.py first so the model's extractions are cached. Reports every field
that differs, so wrong readings are visible per invoice rather than as one score.
"""

from __future__ import annotations

import json
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent
FIELDS = ["invoice_number", "issue_date_raw", "due_date_raw", "supplier_registration_no",
          "subtotal", "total", "headline_total"]
LINE_FIELDS = ["description", "quantity", "unit", "unit_price", "amount", "tax_rate"]


def norm(value):
    """Ignore differences that are not misreads: spacing, yen signs, full-width vs half-width."""
    if value in (None, ""):
        return None
    return unicodedata.normalize("NFKC", str(value)).replace(" ", "").replace("¥", "")


def compare(truth: dict, got: dict) -> list[str]:
    diffs = [f"{f}: expected {truth.get(f)!r}, got {got.get(f)!r}"
             for f in FIELDS if norm(truth.get(f)) != norm(got.get(f))]
    t_lines, g_lines = truth["lines"], got.get("lines", [])
    if len(t_lines) != len(g_lines):
        diffs.append(f"line count: expected {len(t_lines)}, got {len(g_lines)}")
    for i, (t, g) in enumerate(zip(t_lines, g_lines)):
        diffs += [f"lines[{i}].{f}: expected {t.get(f)!r}, got {g.get(f)!r}"
                  for f in LINE_FIELDS if norm(t.get(f)) != norm(g.get(f))]
    affecting = sorted(a["affects_field"] or "" for a in truth["annotations"])
    got_affecting = sorted(a.get("affects_field") or "" for a in got.get("annotations", []))
    if [a for a in affecting if a] != [a for a in got_affecting if a]:
        diffs.append(f"annotations that change a field: expected {affecting}, got {got_affecting}")
    return diffs


def evaluate(source: Path) -> None:
    files = sorted(source.glob("*.json"))
    perfect = 0
    for path in files:
        got = json.loads(path.read_text(encoding="utf-8"))["extraction"]
        truth = json.loads((ROOT / "ground_truth" / path.name).read_text(encoding="utf-8"))
        diffs = compare(truth, got)
        perfect += not diffs
        print(f"{path.stem}: {'OK' if not diffs else str(len(diffs)) + ' difference(s)'}")
        for d in diffs:
            print(f"    {d}")
    print(f"\n[{source.name}] {perfect}/{len(files)} invoices read with no field differences\n")


def main() -> None:
    base = ROOT / "results" / "extractions"
    names = sys.argv[1:] or sorted(p.name for p in base.glob("*") if p.is_dir() and p.name != "fixture")
    if not names:
        raise SystemExit(f"no cached model extractions in {base}; run python run.py first")
    for name in names:
        evaluate(base / name)


if __name__ == "__main__":
    main()
