"""Web review screen for invoices the pipeline held back.

    python review_server.py        # then open http://localhost:8090

Standard library only. Shows every invoice from the last run next to its source
document, highlights the fields that failed a check, and lets a reviewer correct,
approve (register through the accounting API) or reject. Every action is written
to results/audit.log.jsonl with the reviewer's name.
"""

from __future__ import annotations

import json
import mimetypes
import os
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from intake.api_client import AccountingAPI

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "results"
INVOICES = ROOT / "invoices"
PORT = int(os.environ.get("REVIEW_PORT", "8090"))
EDITABLE = {"partner_code", "invoice_number", "issue_date", "due_date"}

api = AccountingAPI(os.environ.get("ACCOUNTING_API_URL", "http://127.0.0.1:8080"),
                    os.environ.get("ACCOUNTING_API_KEY", "demo-key-1234"))


def load_rows() -> list[dict]:
    path = RESULTS / "run.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def save_rows(rows: list[dict]) -> None:
    (RESULTS / "run.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    queue = [r for r in rows if r["status"] == "needs_review"]
    (RESULTS / "review_queue.json").write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")


def page_count(file: str) -> int:
    if not file.lower().endswith(".pdf"):
        return 1
    import pymupdf
    return len(pymupdf.open(INVOICES / file))


def audit(entry: dict) -> None:
    with (RESULTS / "audit.log.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), **entry},
                            ensure_ascii=False) + "\n")


def handle_review(file: str, body: dict) -> tuple[int, dict]:
    rows = load_rows()
    row = next((r for r in rows if r["file"] == file), None)
    if row is None:
        return 404, {"ok": False, "message": "unknown invoice"}
    if row["status"] != "needs_review":
        return 409, {"ok": False, "message": f"already {row['status']}"}
    reviewer = (body.get("reviewer") or "").strip()
    note = (body.get("note") or "").strip()
    if not reviewer or not note:
        return 400, {"ok": False, "message": "reviewer name and a reason are required"}

    if body.get("action") == "reject":
        row["status"] = "rejected_by_reviewer"
        row.setdefault("review", {}).update(reviewer=reviewer, note=note)
        audit({"file": file, "status": "review_rejected", "reviewer": reviewer, "note": note})
        save_rows(rows)
        return 200, {"ok": True, "row": row}

    payload = row.get("payload")
    if not payload:
        return 400, {"ok": False, "message": "nothing was extracted; enter this invoice by hand"}
    changes = {}
    for key, value in (body.get("edits") or {}).items():
        if key in EDITABLE and value != payload.get(key):
            changes[key] = {"from": payload.get(key), "to": value}
            payload[key] = value
    if not payload.get("partner_code"):
        return 400, {"ok": False, "message": "choose a partner from the master (add new suppliers there first)"}

    status, resp = api.register(payload)
    if not resp.get("success"):
        err = resp.get("error") or {}
        audit({"file": file, "status": "review_approve_failed", "reviewer": reviewer, "note": note,
               "changes": changes, "error": err})
        return 422, {"ok": False, "message": f"{err.get('code')}: {err.get('message')}", "details": err.get("details")}

    row["status"] = "registered_after_review"
    row["accounting_id"] = resp["data"]["accounting_id"]
    row.setdefault("review", {}).update(reviewer=reviewer, note=note, changes=changes)
    audit({"file": file, "status": "review_approved", "reviewer": reviewer, "note": note,
           "changes": changes, "accounting_id": row["accounting_id"]})
    save_rows(rows)
    return 200, {"ok": True, "row": row}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _json(self, status: int, data) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        path = unquote(self.path.split("?")[0])
        if path in ("/", "/index.html"):
            self._send(200, (ROOT / "web" / "review.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/run":
            try:
                partners = api.partners()
            except Exception as exc:  # API not running: still show the run, without approve
                partners, error = [], str(exc)
            else:
                error = None
            rows = load_rows()
            for row in rows:
                row["pages"] = page_count(row["file"])
            self._json(200, {"rows": rows, "partners": partners, "api_error": error})
        elif path.startswith("/page/"):
            # PDFs are rendered to PNG here so every browser shows them the same way.
            name, _, page = path[len("/page/"):].rpartition("/")
            target = (INVOICES / name).resolve()
            if target.parent != INVOICES.resolve() or not target.is_file() or target.suffix.lower() != ".pdf":
                self._json(404, {"ok": False})
                return
            import pymupdf
            doc = pymupdf.open(target)
            index = int(page) if page.isdigit() else 0
            if index >= len(doc):
                self._json(404, {"ok": False})
                return
            self._send(200, doc[index].get_pixmap(dpi=130).tobytes("png"), "image/png")
        elif path.startswith("/doc/"):
            target = (INVOICES / path[len("/doc/"):]).resolve()
            if target.parent != INVOICES.resolve() or not target.is_file():
                self._json(404, {"ok": False})
                return
            self._send(200, target.read_bytes(), mimetypes.guess_type(target.name)[0] or "application/octet-stream")
        else:
            self._json(404, {"ok": False})

    def do_POST(self):
        path = unquote(self.path)
        if not path.startswith("/api/review/"):
            self._json(404, {"ok": False})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            self._json(400, {"ok": False, "message": "invalid JSON"})
            return
        status, data = handle_review(path[len("/api/review/"):], body)
        self._json(status, data)


def main() -> None:
    if not (RESULTS / "run.json").exists():
        raise SystemExit("No results yet. Run: python run.py")
    print(f"Review screen: http://localhost:{PORT}   (Ctrl+C to stop)")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
