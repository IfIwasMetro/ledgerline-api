# Ledgerline API

A double-entry financial ledger service built with **FastAPI**, **SQLAlchemy (async)**, **Alembic**, and **PostgreSQL**, designed around append-only postings, idempotency, and deterministic row-level concurrency control.

## Key Engineering Decisions

* **Integer Minor Units (`BigInteger`)**: All monetary amounts are stored as signed 64-bit integers in minor currency units (e.g., kobo or cents) rather than floating-point numbers to eliminate rounding drift.
* **Zero-Sum Double-Entry Model**: Every `JournalEntry` groups `LedgerPosting` legs whose signed values (`+amount` debit, `-amount` credit) must sum to `0` across a single currency before commit.
* **Append-Only Auditability & Reversals**: Postings are never updated or deleted in place. Corrections are recorded as new reversing journal entries linked via `reversed_entry_id` (enforced unique in PostgreSQL so an entry cannot be reversed twice).
* **Idempotency Under Retries**: Requests include an `idempotency_key` with a database unique constraint so retries safely return the original journal entry without duplicating postings.
* **Deadlock-Safe Concurrency Control**: Affected `Account` rows are locked in deterministic UUID order (`ORDER BY id ASC FOR UPDATE`) inside the transaction, and account balances are checked against `allow_negative` rules before committing.

## Project Structure

```text
ledgerline-api/
├── alembic/
├── app/
│   ├── api/
│   │   └── routes/
│   │       └── ledger.py
│   ├── core/
│   │   ├── config.py
│   │   └── db.py
│   ├── models/
│   │   └── ledger.py
│   ├── schemas/
│   │   └── ledger.py
│   ├── services/
│   │   └── ledger_service.py
│   └── main.py
├── tests/
│   └── test_ledger.py
├── pyproject.toml
└── README.md