# Submission

- Name: Mohammed Touhid E Elahi
- Submission date (YYYY-MM-DD): 2026-12-10
- Hours actually spent: about 4 (breakdown at the end of section 3)
- Repository / how to run it: https://github.com/Touhid3elahi/venturas-invoice-intake. `pip install -r requirements.txt`, set `GEMINI_API_KEY`, then `python run.py --reset`. Review screen: `python review_server.py` → http://localhost:8090. Details in `README.md`.
- Demo video (3 min): https://youtu.be/qyx2kQ9gACo

## 1. Understanding the request

**What the client described:** invoices are typed by hand, month-end close means overtime, and a typo nearly caused the same invoice to be paid twice. The CEO asks whether AI can read them.

**What I set out to solve:** stop wrong money leaving the company, while removing the typing.

Overtime is recoverable; a wrong or double payment often is not. So the goal I worked to is:

> Register the invoices a machine can verify, and put the rest in front of a person with the reason. Never register something unverified just to raise the automation rate.

So the measure is wrong registrations first (target: zero), typing removed second.

## 2. What you would have asked the client

| What you wanted to ask | The assumption you made | Why |
|---|---|---|
| What if a supplier is not in the partner master (invoice 10, 新星ロジスティクス)? | Do not register it; hold it for a person. | A fake supplier is a common fraud route. |
| Is a handwritten change authoritative (invoice 08: "→3/15 に変更")? | No. Keep the printed value until a person confirms with the supplier. | The paper cannot say who wrote it. |
| Invoice 09 prints a total 1 yen above subtotal + tax. Pay it? | No. Hold it for a corrected invoice. | The API rejects such totals, and editing a supplier's amount breaks the audit trail. |
| Is one invoice ever sent twice on purpose? | No. Same supplier + invoice number is the same bill. | A false "duplicate" costs one look; a missed one is a double payment. |
| Can invoice data go to an external AI service? | Samples: yes. Real data: not on a free tier. | Free-tier content is used to improve Google's products; paid-tier content is not (pricing page). |

## 3. Scoping decisions

**What you built**

In this order; each step is useless without the one before:

1. **Extraction** by an LLM into a fixed JSON schema.
2. **Conversion and verification** in code; every check says why it failed.
3. **Registration** through the accounting API, from one command (`python run.py`).
4. **A review screen** for held invoices: original document next to the data, a name and a reason required, an append-only audit log.

**What you left out, and why**

| Cut | Why |
|---|---|
| Editing amounts in review | Deliberate, not a time cut: a wrong amount needs a corrected invoice. |
| Adding new suppliers from the review screen | Supplier onboarding belongs to the accounting master. |
| Login, roles, database | One reviewer in the prototype; the audit log records who did what. |
| Japanese UI labels | Matters for production, since the users are Japanese; English was enough for the prototype. |

Hours, about 4 in total: reading the request and invoices, and scoping 1h; building the pipeline, checks and review screen with AI 1h; real runs and fixes (model availability, the PDF font problem, re-run) 1h; testing and checking every result against the invoices 1h. Using AI for the code is what kept this under 8 hours; the time went into deciding what to build and verifying what was read.

## 4. Design and technology choices

```
invoice (PDF/JPG) → LLM reads it → code converts → code verifies → decision
  AUTO         → POST /invoices
  NEEDS_REVIEW → review screen → POST after approval
  REJECTED     → never registered (duplicate)
```

**The model reads; code decides.** Arithmetic, date conversion and matching are plain Python, deterministic and unit-tested; a model's arithmetic is neither.

| Choice | Why | Decided against |
|---|---|---|
| Gemini (`gemini-3.5-flash-lite`) on the free tier | Reads PDFs and images directly and returns JSON that follows a schema. `gemini-3.8-flash` did not respond on the free tier, so flash-lite is the default and produced every result. | Separate OCR + LLM: two failure points. Local model: weaker on Japanese scans. Claude via API: needs paid credit. Amazon Bedrock or Vertex AI: right for production (section 7), but cloud account and model-access setup adds nothing for 12 sample invoices. |
| The model behind a small interface | Only `intake/extractor.py` knows the SDK; another provider is one new class with the same `extract()` method. | One SDK called throughout the code. |

## 5. How you used AI, and how you checked it

**What you delegated to AI**

- **Reading the invoices** (Gemini), told to copy values as printed, never calculate or correct, and list handwriting, stamps and uncertain fields separately.
- **Writing code** (Claude, as a pair programmer). I decided what to build, which checks to run and what goes to review, and reviewed the verification and decision logic. The domain decisions came from my work on purchasing systems in Japan.

**How you verified the output**

I did not trust any single number the model returned:

| Check | Catches | Does not catch |
|---|---|---|
| Recompute qty × price, subtotal, tax per rate, total, headline 御請求金額 | A misread digit in any amount | Misread invoice number, date or supplier name; a line missing both quantity and unit price is checked through totals only |
| Registration number (登録番号) and name match the same supplier in the master | Wrong, look-alike or unknown supplier | Amounts |
| Text-layer PDFs: invoice number, line amounts and total appear literally in the text | Misread invoice numbers | Scans and images |
| Same supplier + invoice number (ignoring full-width/half-width, case, spaces, dash style), in the API or earlier in the batch | Double payment | A misread invoice number on a scan |
| Handwriting that may change a field | Unauthorised changes to payment terms | Handwriting the model misses |
| Fields the model marks as uncertain | Low-confidence reads | Confident misreads |

The gap I could not close is a **misread invoice number on a scan**: arithmetic passes, there is no text layer, and on a re-sent copy the duplicate check misses it (section 8).

All results here come from real runs of `gemini-3.5-flash-lite` (the first before and the second after the text-layer fix; every number below is from the second, recorded in `results/`), compared with my hand-read `ground_truth/` by `evaluate.py`. Of 12 invoices, 10 had no field difference, and wrong registrations were zero: the eight registered invoices matched the ground truth in every field. The two with differences are 07 and 08, both below, and both were stopped by the checks.

On 01, 02 and 03, the PDFs with a text layer, the unit (単位) column came back empty on every line in my first run because their fonts are not embedded, so all three were held ("no unit; the API requires one"). The fix was to send the PDF's text layer together with the page. After the fix, all three read correctly and register.

**A case where the AI got it wrong**

Invoice 07 (skewed scan): quantity and unit price shifted down one row, so line 2 carried line 1's 120 and 1,250 next to its own amount of 136,000, which was read correctly. Code stopped it twice: as a duplicate of 01, and because line 1 had lost its unit. The quantity × price check did not run on it but covers this error: 120 × 1,250 = 150,000, not 136,000. The same misread happened again in the second run, so it is not a one-off.

Invoice 08: the handwritten "→3/15 に変更" moves the due date (2/25 → 3/15), but it is written across the bank account line, so the model read it as "1234567 5 に変更" and reported a change to the bank details. It was still held: any handwriting that may change a field is held and the printed value kept. The misreading would matter if the reviewer trusted the note text instead of the document, so the screen shows the original next to the data.

## 6. Integrating with the accounting system

The checks mirror the API's rules (integer yen, tax rounded down per code, totals that add up, known partner, no duplicate), so invoices are stopped **before** the API with a readable reason. If the API still rejects one, it goes to review with the API's error code. The table is the second real run, after the text-layer fix.

| Invoice | Result | How you handled it |
|---|---|---|
| 01 YM-2026-0107 | Registered | Text-layer PDF; units now read thanks to the text layer (held in the first run: "no unit") |
| 02 OSK-26-0112 | Registered | Two pages, 26 lines; held in the first run for the same reason |
| 03 TF-2026-0115 | Registered | Mixed 8% / 10%; held in the first run for the same reason |
| 04 SATO-260118 | Registered | Handwritten receipt note "受領 1/20 経理" logged, ignored |
| 05 MIT-2026-011 | Registered | Lump-sum lines sent with `quantity: null` |
| 06 YM-2026-0122 | Registered | Printed as ヤマダ製作所; matched by alias and registration number |
| 07 YM-2026-0107 | **Rejected** | Duplicate of `invoice_01.pdf` earlier in the batch |
| 08 TF-2026-0125 | **Review** | Handwritten "→3/15 に変更" (new due date), read by the model as a bank-details change. Printed values kept until the reviewer confirms with the supplier |
| 09 OSK-26-0128 | **Review** | 134,088 + 13,408 = 147,496, but 147,497 is printed. Needs a corrected invoice |
| 10 SSL-2026-0203 | **Review** | Supplier not in the partner master; must be added there first |
| 11 SATO-260205 | Registered | 令和8年 dates converted in code to 2026 |
| 12 MIT-2026-014 | Registered | Discount line `△30,000` sent as `-30000` |

## 7. Cost, limits, and risk in production

- **Cost per invoice** (and what makes it up): about USD 0.002. One model call per invoice; the 12 samples averaged 1,528 input and 625 output tokens (thinking included; 18,332 and 7,501 in total, text layer included). Paid-tier price of `gemini-3.5-flash-lite` (Gemini API pricing page, 2026-12-08): USD 0.30 per 1M input tokens, USD 2.50 per 1M output. So (1,528 × 0.30 + 625 × 2.50) / 1,000,000; output is about 77% of it. The 26-line invoice 02 alone used 2,553 input and 2,218 output tokens.
- **Monthly cost at 1,000 invoices per month**: about USD 2 on the paid tier (a few hundred yen). The cost that matters is reviewer time, not the model.
- **Processing time per invoice**: 3.1 seconds on average for the model call (2.3 to 5.6 seconds; about 37 seconds for all 12). Invoices are processed one at a time, so 1,000 take about 50 minutes.
- **Where this breaks first**:
  1. Rate limits and provider availability. In one run the model returned `503 UNAVAILABLE` for one invoice; it was held, not registered, and the next run re-read only that invoice because results are cached. 1,000 invoices at month-end need a paid tier or a queue spread over the month.
  2. Data handling: free-tier content is used to improve Google's products, so real invoices must not go there. In production I would use the AI service of the cloud the client already runs (Amazon Bedrock on AWS, or Vertex AI on Google Cloud) in the Tokyo region, so invoice data stays in Japan, inside the client's own account, and is not used for training. Only `intake/extractor.py` changes.
  3. New supplier layouts and poor scans. These show up as review items, not wrong registrations, so the review rate is the number to watch.
- **How you would find out if something was registered incorrectly**: every pipeline and review decision is a line in `results/audit.log.jsonl`, and the model's raw output is kept in `results/extractions/`. I would add a monthly reconciliation against supplier statements and a weekly re-check of a sample of auto-registered invoices.

## 8. What you would do with another 8 hours

1. **A second, independent read of the invoice number and total on scans** (a second model call or a cheap OCR pass). It closes the one gap the checks cannot cover and protects the double-payment case directly.
2. **A month on the client's real invoices in "verify only" mode** (`--dry-run`), next to the manual process, to measure the real review rate.
3. **Japanese UI and notifications for the review queue.** Last, because a faster review of unverified data is not the priority.
