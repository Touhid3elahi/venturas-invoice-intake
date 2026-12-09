"""Extract -> convert -> verify -> decide -> register, for a folder of invoices."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from . import checks
from . import normalize as nz
from .api_client import AccountingAPI

SUPPORTED = {".pdf", ".jpg", ".jpeg", ".png"}


def process_file(path: Path, extractor, partners, registered, seen_in_batch) -> tuple[checks.Result, dict]:
    result = checks.Result(file=path.name, payload=None, partner=None)
    try:
        ext, meta = extractor.extract(path)
    except Exception as exc:  # one unreadable file must not stop the batch
        result.add(checks.REVIEW, "extraction", f"extraction failed: {exc}")
        return result, {"error": str(exc)}

    result.partner = checks.match_partner(ext, partners, result)
    # Duplicates are checked first and independently of the rest, so a re-sent invoice
    # is marked as a duplicate even when another check also fails on it.
    number = nz.normalize_invoice_number(ext.invoice_number)
    if result.partner and number:
        key = (result.partner["partner_code"], number)
        checks.check_duplicate({"partner_code": key[0], "invoice_number": key[1]}, registered, seen_in_batch, result)
        seen_in_batch.setdefault(key, path.name)
    payload = checks.build_payload(ext, result.partner, result)
    checks.check_annotations(ext, result)
    checks.check_uncertain(ext, result)
    if payload is not None:
        checks.check_arithmetic(ext, payload, result)
        checks.check_dates(payload, result)
        checks.check_text_layer(path, ext, payload, result)
    result.payload = payload
    return result, meta


def run(invoice_dir: Path, extractor, api: AccountingAPI, out_dir: Path, dry_run: bool = False) -> list[dict]:
    partners = api.partners()
    registered = api.invoices()
    seen_in_batch: dict = {}
    rows = []

    files = sorted(p for p in invoice_dir.iterdir() if p.suffix.lower() in SUPPORTED)
    for n, path in enumerate(files, 1):
        print(f"  [{n}/{len(files)}] {path.name} ...", end="", flush=True)
        try:
            result, meta = process_file(path, extractor, partners, registered, seen_in_batch)
        except Exception as exc:  # a failing check must hold this invoice, not stop the batch
            result, meta = checks.Result(file=path.name, payload=None, partner=None), {"error": repr(exc)}
            result.add(checks.REVIEW, "internal", f"verification stopped unexpectedly: {exc!r}")
        api_response = None

        if result.decision == "AUTO" and not dry_run:
            status, body = api.register(result.payload)
            api_response = {"status": status, **body}
            if body.get("success"):
                registered.append(body["data"])
            else:
                # Our checks mirror the API's rules, so this should be rare. If it happens,
                # the API is the authority: keep the invoice for a person, with its reason.
                err = body.get("error") or {}
                result.add(checks.REVIEW, "api", f"{err.get('code')}: {err.get('message')} {err.get('details') or ''}")

        row = {
            **result.to_dict(),
            "status": _status(result, api_response, dry_run),
            "accounting_id": ((api_response or {}).get("data") or {}).get("accounting_id"),
            "extraction_meta": meta,
            "api_response": api_response,
            "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }
        rows.append(row)
        # Written after every invoice, so an interrupted run still has a record of what it registered.
        _audit(row, out_dir)
        _write_outputs(rows, out_dir)
        print(f" {row['status']}" + (" (cached)" if meta.get("cached") else f" ({meta.get('seconds', 0)}s)"))

    _write_outputs(rows, out_dir)
    return rows


def _status(result: checks.Result, api_response: dict | None, dry_run: bool) -> str:
    if result.decision == "REJECTED":
        return "rejected_duplicate"
    if result.decision == "AUTO":
        if dry_run:
            return "would_register"
        return "registered" if api_response and api_response.get("success") else "needs_review"
    return "needs_review"


def _write_outputs(rows: list[dict], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "run.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    queue = [r for r in rows if r["status"] == "needs_review"]
    (out_dir / "review_queue.json").write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")


def _audit(r: dict, out_dir: Path) -> None:
    """Append-only audit log: one line per decision, never rewritten."""
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / "audit.log.jsonl").open("a", encoding="utf-8") as log:
        log.write(json.dumps({
            "at": r["processed_at"], "file": r["file"], "status": r["status"],
            "accounting_id": r["accounting_id"], "model": r["extraction_meta"].get("model"),
            "findings": [f"{f['severity']}:{f['check']}" for f in r["findings"]],
        }, ensure_ascii=False) + "\n")
