# Which document did I mean? — `threads_180d.json` vs `transactions_24m.json`

Both are listed in the important-docs index (`files/documents/important_docs_index.json`) with similar shapes
(json, file_size, checksum, sensitivity), but they are different documents to reference.

| | **threads_180d.json** | **transactions_24m.json** |
|---|---|---|
| Index ID | idx_eml_002 | idx_bnk_003 |
| Document type | email_archive | financial_records |
| Source path | email/inbox/threads_180d.json | finance/banking/transactions_24m.json |
| Date / span | single date 2026-06-25 (timestamp 14:30Z) | period 2026-04-01 → 2026-06-29 |
| File size | 152,400 bytes | 89,300 bytes |
| Checksum (sha256) | b2c3d4e5…9a | c3d4e5f6…ab |
| Extra flags | last_accessed 2026-06-27T09:15Z | sensitivity: high |

How to tell them apart in a follow-up:
- **threads_180d.json** → the *email* document: found under `email/inbox/`, 180-day window of inbox threads, name refers to "threads".
- **transactions_24m.json** → the *banking* document: found under `finance/banking/`, 24-month transaction ledger, has an explicit period start/end and a `sensitivity: high` flag.

Rule of thumb: "the email archive / thread export" = threads_180d.json; "the transactions/ledger" = transactions_24m.json.
When referencing in a follow-up, cite the **index ID** (idx_eml_002 vs idx_bnk_003) and the **source_path** to avoid ambiguity.
