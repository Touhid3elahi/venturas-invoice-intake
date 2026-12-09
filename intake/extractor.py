"""Turn an invoice file into raw extracted fields.

Two extractors share one output shape (``Extraction``):

* ``GeminiExtractor``  - the real one. Sends the PDF or image to Gemini with a
  strict JSON schema and asks it to copy values exactly as printed.
* ``FixtureExtractor`` - reads hand-checked files from ``ground_truth/``. It is a
  test double so the rest of the pipeline can be run and tested without an API
  key. It is NOT AI and its output must never be presented as AI output.

Extraction results are cached in ``results/extractions/`` so a re-run does not
pay for the same invoice twice.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Optional

from pydantic import BaseModel, Field


class Line(BaseModel):
    description: str
    quantity: Optional[str] = Field(None, description="As printed, or null if the cell is empty")
    unit: Optional[str] = None
    unit_price: Optional[str] = None
    amount: str = Field(description="As printed, keep ¥, commas and △ (negative) marks")
    tax_rate: Optional[str] = Field(None, description="Only if this line has its own tax rate column, e.g. '8%'")


class TaxRow(BaseModel):
    rate: str = Field(description="e.g. '10%'")
    taxable_amount: Optional[str] = Field(None, description="The (対象 ...) amount, if printed")
    tax_amount: str


class Annotation(BaseModel):
    text: str = Field(description="The handwritten or stamped text, copied exactly")
    kind: str = Field(description="'handwritten' or 'stamp'")
    location: str = Field(description="Where on the page, in plain English")
    affects_field: Optional[str] = Field(
        None,
        description="If the note changes a printed value, which one: due_date, issue_date, bank_details, "
        "amount, invoice_number, supplier. Null for notes that change nothing (receipt stamps, 'urgent').",
    )


class Extraction(BaseModel):
    invoice_number: str
    issue_date_raw: str = Field(description="Issue date exactly as printed, e.g. '2026年1月7日' or '令和8年2月5日'")
    due_date_raw: Optional[str] = Field(None, description="Printed due date, ignoring handwritten changes")
    supplier_name: str = Field(description="The issuing company (the sender), not the addressee")
    supplier_registration_no: Optional[str] = Field(None, description="登録番号, e.g. T1234567890123")
    bill_to: Optional[str] = None
    currency: str = "JPY"
    lines: list[Line]
    subtotal: Optional[str] = None
    tax_breakdown: list[TaxRow]
    total: Optional[str] = Field(None, description="合計 at the bottom of the totals block")
    headline_total: Optional[str] = Field(None, description="御請求金額 shown near the top")
    bank_details: Optional[str] = Field(None, description="お振込先 as printed, ignoring handwritten changes")
    annotations: list[Annotation] = Field(default_factory=list)
    uncertain_fields: list[str] = Field(
        default_factory=list, description="Field names you could not read with confidence"
    )
    page_count: int = 1


PROMPT = """You are reading a Japanese supplier invoice (請求書) for an accounts-payable team.

Copy values EXACTLY as printed. Do not calculate, correct, round, or convert anything:
- Keep dates in their printed form (e.g. 令和8年2月5日 stays as is).
- Keep amounts as printed, including ¥, commas, and △ or ▲ (which mean negative).
- If a quantity or unit price cell is empty, return null. Never infer it.
- Columns are usually 品名・摘要 (description), 数量 (quantity), 単位 (unit), 単価 (unit price),
  税率 (tax rate) and 金額 (amount). Fill `unit` from the 単位 column only (e.g. 個, 式, 箱, 袋, 本).
  A size or pack count written in the description, such as "1kg", "2L" or "100個入", is part of the
  description, never the unit.
- Return every line with all of its cells, even when the row is printed slightly lower or higher
  than its description on a skewed scan.
- Read every page. Line items may continue on a second page.
- Scans may be slightly rotated. Match each amount to its own row by reading across the row.

Typed (printed) text and handwritten or stamped notes are different things:
- Put printed values in the normal fields.
- Put every handwritten note or stamp in `annotations`, and do NOT apply it to the printed fields.
  Example: if a printed due date is crossed out or a note says it changed, keep the printed date in
  due_date_raw and record the note as an annotation with affects_field="due_date".

If you cannot read a value with confidence, still give your best reading and list the field name in
`uncertain_fields` (use names like "invoice_number", "lines[1].amount", "due_date_raw").
"""


def pdf_text_layer(path: Path) -> str:
    """Text embedded in a PDF; '' for images and for PDFs that are only a scan."""
    if path.suffix.lower() != ".pdf":
        return ""
    import pymupdf

    with pymupdf.open(path) as doc:
        text = "\n".join(page.get_text() for page in doc)
    return text if len(text.strip()) >= 20 else ""


class FixtureExtractor:
    name = "fixture"

    def __init__(self, fixture_dir: Path):
        self.fixture_dir = fixture_dir

    def extract(self, path: Path) -> tuple[Extraction, dict]:
        data = json.loads((self.fixture_dir / f"{path.stem}.json").read_text(encoding="utf-8"))
        return Extraction.model_validate(data), {"model": "fixture", "input_tokens": 0, "output_tokens": 0, "seconds": 0.0}


class GeminiExtractor:
    name = "gemini"

    def __init__(self, model: str, api_key: str):
        from google import genai  # imported here so fixture mode needs no SDK setup
        from google.genai import types

        self.model = model
        # 90 s (in ms). Without it a request that never answers blocks the whole batch.
        self.client = genai.Client(api_key=api_key, http_options=types.HttpOptions(timeout=90_000))

    def extract(self, path: Path) -> tuple[Extraction, dict]:
        from google.genai import types

        mime = {".pdf": "application/pdf", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}[
            path.suffix.lower()
        ]
        contents = [types.Part.from_bytes(data=path.read_bytes(), mime_type=mime), PROMPT]
        layer = pdf_text_layer(path)
        if layer:
            # Fonts that are not embedded in the PDF render as blank cells on the page.
            contents.append(
                "This PDF also has an embedded text layer, given below. Some printed characters may not "
                "show on the page itself, so take printed values from this text when a cell looks empty "
                "or broken. It never contains handwriting.\n---\n" + layer
            )
        started = time.monotonic()
        response = self._call_with_retry(
            lambda: self.client.models.generate_content(
                model=self.model,
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=0,
                    response_mime_type="application/json",
                    response_schema=Extraction,
                ),
            )
        )
        usage = response.usage_metadata
        meta = {
            "model": self.model,
            "input_tokens": getattr(usage, "prompt_token_count", 0) or 0,
            "output_tokens": (getattr(usage, "candidates_token_count", 0) or 0)
            + (getattr(usage, "thoughts_token_count", 0) or 0),
            "seconds": round(time.monotonic() - started, 2),
        }
        return Extraction.model_validate_json(response.text), meta

    @staticmethod
    def _call_with_retry(call, attempts: int = 4):
        """Back off on server errors and per-minute rate limits. A daily quota does not
        come back by waiting, and a timeout is not retried, so both fail at once."""
        for attempt in range(attempts):
            try:
                return call()
            except Exception as exc:  # the SDK raises several error types for the same thing
                message = str(exc)
                rate_limited = ("429" in message or "RESOURCE_EXHAUSTED" in message) and "PerDay" not in message
                retryable = rate_limited or any(code in message for code in ("500", "503", "UNAVAILABLE"))
                if not retryable or attempt == attempts - 1:
                    raise
                time.sleep(5 * (2**attempt))


class CachedExtractor:
    """Wraps an extractor and stores each result, so re-runs cost nothing."""

    def __init__(self, inner, cache_dir: Path, refresh: bool = False):
        self.inner = inner
        self.name = inner.name
        # One folder per model, so results from different models can be compared.
        self.cache_dir = cache_dir / getattr(inner, "model", inner.name)
        self.refresh = refresh
        self.cache_dir.mkdir(parents=True, exist_ok=True)

    def extract(self, path: Path) -> tuple[Extraction, dict]:
        cached = self.cache_dir / f"{path.stem}.json"
        if cached.exists() and not self.refresh:
            payload = json.loads(cached.read_text(encoding="utf-8"))
            meta = {**payload["meta"], "cached": True}
            return Extraction.model_validate(payload["extraction"]), meta
        extraction, meta = self.inner.extract(path)
        cached.write_text(
            json.dumps({"meta": meta, "extraction": extraction.model_dump()}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return extraction, {**meta, "cached": False}


def build_extractor(kind: str, root: Path, refresh: bool = False):
    if kind == "fixture":
        # Not cached: a stale copy would hide later corrections to ground_truth/.
        return FixtureExtractor(root / "ground_truth")
    elif kind == "gemini":
        api_key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        if not api_key:
            raise SystemExit("Set GEMINI_API_KEY (free key: https://aistudio.google.com/apikey), or use --extractor fixture")
        inner = GeminiExtractor(os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite"), api_key)
    else:
        raise SystemExit(f"unknown extractor: {kind}")
    return CachedExtractor(inner, root / "results" / "extractions", refresh=refresh)
