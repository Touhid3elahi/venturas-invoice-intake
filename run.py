"""One command: start the accounting API if needed, process every invoice, print a report.

    python run.py                      # Gemini extraction (needs GEMINI_API_KEY)
    python run.py --extractor fixture  # no API key: uses hand-checked ground truth
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from intake.api_client import AccountingAPI
from intake.extractor import build_extractor
from intake import pipeline

ROOT = Path(__file__).resolve().parent
# 127.0.0.1, not localhost: on Windows each localhost call waits ~2 s on IPv6 first.
API_URL = os.environ.get("ACCOUNTING_API_URL", "http://127.0.0.1:8080")
API_KEY = os.environ.get("ACCOUNTING_API_KEY", "demo-key-1234")


def ensure_api(api: AccountingAPI) -> None:
    state = api.health()
    if state == "ok":
        return
    if state == "other":
        raise SystemExit(
            f"Another program is already using {API_URL} (it is not the accounting API).\n"
            "Stop it first. Windows: netstat -ano | findstr :8080   then   taskkill /PID <pid> /F\n"
            "macOS/Linux: lsof -i :8080"
        )
    print("Starting the mock accounting API (accounting_api.py) ...")
    # Left running after this script exits: its data lives in memory only, and the
    # review step (python review_server.py) needs the same instance.
    proc = subprocess.Popen([sys.executable, str(ROOT / "accounting_api.py")],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        if api.health() == "ok":
            print(f"  API running at {API_URL} (pid {proc.pid}); stop it when done")
            return
        time.sleep(0.1)
    raise SystemExit("The accounting API did not start on " + API_URL)


def print_report(rows: list[dict]) -> None:
    print()
    print(f"{'file':<16} {'status':<20} {'partner':<8} {'invoice no':<14} {'total':>11}  reason")
    print("-" * 110)
    for r in rows:
        p = r["payload"] or {}
        reasons = [f"{f['check']}: {f['message']}" for f in r["findings"] if f["severity"] != "INFO"]
        total = p.get("total_amount")
        print(f"{r['file']:<16} {r['status']:<20} {p.get('partner_code') or '-':<8} "
              f"{p.get('invoice_number') or '-':<14} {total if total is not None else '-':>11}  "
              f"{r['accounting_id'] or (reasons[0] if reasons else '')}")
        for extra in reasons[1:]:
            print(f"{'':<74}{extra}")
    counts: dict[str, int] = {}
    for r in rows:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    tokens_in = sum(r["extraction_meta"].get("input_tokens", 0) for r in rows if not r["extraction_meta"].get("cached"))
    tokens_out = sum(r["extraction_meta"].get("output_tokens", 0) for r in rows if not r["extraction_meta"].get("cached"))
    print("-" * 110)
    print("  ".join(f"{k}: {v}" for k, v in sorted(counts.items())),
          f"| new tokens this run: in {tokens_in:,} / out {tokens_out:,}")
    print("Details: results/run.json   Review queue: results/review_queue.json")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--extractor", choices=["gemini", "fixture"], default="gemini")
    parser.add_argument("--invoices", type=Path, default=ROOT / "invoices")
    parser.add_argument("--reset", action="store_true", help="delete all invoices in the accounting API first")
    parser.add_argument("--refresh", action="store_true", help="ignore cached extractions and call the model again")
    parser.add_argument("--dry-run", action="store_true", help="verify only, do not register")
    args = parser.parse_args()

    api = AccountingAPI(API_URL, API_KEY)
    ensure_api(api)
    if args.reset:
        print(f"Reset: removed {api.reset()} registered invoices")

    extractor = build_extractor(args.extractor, ROOT, refresh=args.refresh)
    print(f"Extractor: {extractor.name}" + ("  (test fixture, not AI)" if extractor.name == "fixture" else ""))
    rows = pipeline.run(args.invoices, extractor, api, ROOT / "results", dry_run=args.dry_run)
    print_report(rows)

    if any(r["status"] == "needs_review" for r in rows):
        print("\nNext: python review_server.py   then open http://localhost:8090 to review held invoices")


if __name__ == "__main__":
    main()
