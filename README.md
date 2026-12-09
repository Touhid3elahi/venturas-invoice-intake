# Invoice intake: AI extraction with verification before registration

Reads supplier invoices (PDF and scans), verifies every value the model read,
registers the safe ones into the accounting API, and holds the rest for a person.

## Run it (one command)

Requires Python 3.10+.

```bash
pip install -r requirements.txt
export GEMINI_API_KEY=...          # free key: https://aistudio.google.com/apikey
python run.py --reset
```

`run.py` starts the mock accounting API (`accounting_api.py`, unchanged) if it is not
already running on port 8080, processes every file in `invoices/`, registers what
passed, and prints one line per invoice. The API is left running so the review step
can use it.

Windows (PowerShell): `$env:GEMINI_API_KEY="..."` instead of `export`.

| Command | What it does |
|---|---|
| `python run.py --reset` | Clear the API, then process all invoices |
| `python run.py --dry-run` | Verify only, register nothing |
| `python run.py --refresh` | Call the model again instead of using cached results |
| `python run.py --extractor fixture` | Run without an API key (see below) |
| `python review_server.py` | Review screen at http://localhost:8090: invoice next to the data, problem fields highlighted, correct / approve / reject |
| `python evaluate.py` | Compare the model's readings with the hand-checked answers |
| `python -m unittest discover tests` | Unit tests for conversion and checks |

Settings (environment variables): `GEMINI_MODEL` (default `gemini-3.5-flash-lite`),
`ACCOUNTING_API_URL`, `ACCOUNTING_API_KEY`.

## How it works

```
invoice file ──> model reads it ──> code converts ──> code verifies ──> decision
 (PDF / JPG)     (copy as printed)   (dates, yen,      (see below)       ├─ AUTO: register via API
                                      tax codes)                         ├─ NEEDS_REVIEW: review queue
                                                                         └─ REJECTED: duplicate, never registered
```

The model only reads. It is told to copy values exactly as printed and to report
handwriting separately. Everything that needs judgement or arithmetic is plain code:

| Step | File | What it guards against |
|---|---|---|
| Convert printed values | `intake/normalize.py` | 令和 era dates, `¥`, `△` negatives, `8%` → `T08` |
| Match supplier | `intake/checks.py` `match_partner` | Registration number (登録番号) and name must both match the master |
| Recompute amounts | `check_arithmetic` | Any misread digit: qty × price, subtotal, tax per rate (rounded down, like the API), total, headline total |
| PDF text layer | `check_text_layer` | Misread invoice numbers, which arithmetic cannot catch |
| Handwriting | `check_annotations` | A handwritten change to a payment field is never applied automatically |
| Duplicates | `check_duplicate` | Same supplier + invoice number, against the API and earlier files in the batch |
| Model confidence | `check_uncertain` | Fields the model itself flagged |

## Review screen

`python review_server.py`, then open http://localhost:8090. Each held invoice is
shown next to the original document. Fields a check pointed at are highlighted.
The reviewer can change the supplier, invoice number or dates, then approve or reject;
both need a name and a reason, and both are written to the audit log. Amounts cannot
be edited: if the supplier's numbers are wrong (invoice 09), the right fix is a
corrected invoice from the supplier, not a change on our side. The accounting API
still validates every approval.

Outputs in `results/`: `run.json` (everything), `review_queue.json`,
`audit.log.jsonl` (append-only, includes reviewer decisions), and
`extractions/` (cached model output, so a re-run costs nothing).

## The fixture extractor

`--extractor fixture` reads `ground_truth/`, a hand-checked transcription of each
sample invoice. It is not AI. It exists so the verification and registration logic
can be run and tested without an API key, and so `evaluate.py` can measure the model.

## Results on the 12 samples

| Invoice | Result | Why |
|---|---|---|
| 01, 02, 03, 05, 06, 11, 12 | Registered | All checks pass (02 has a second page, 03 mixes 8% and 10%, 06 uses a katakana alias, 11 uses 令和 dates, 12 has a discount line) |
| 04 | Registered | Handwritten receipt stamp recorded and ignored |
| 07 | Rejected | Same invoice as 01 (YM-2026-0107), scanned a second time |
| 08 | Review | Handwritten "→3/15 に変更" may change the due date |
| 09 | Review | Printed total is 1 yen more than subtotal + printed tax |
| 10 | Review | Supplier is not in the partner master |
