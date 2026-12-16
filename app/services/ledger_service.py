import uuid
from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ledger import (
    Account,
    AccountStatus,
    AccountType,
    JournalEntry,
    LedgerPosting,
)
from app.schemas.ledger import (
    AccountCreate,
    JournalEntryCreate,
    PostingDirection,
    ReversalCreate,
    TransferCreate,
)


def _to_signed_amount(direction: PostingDirection, amount: int) -> int:
    return amount if direction == PostingDirection.DEBIT else -amount


async def get_account_balance(db: AsyncSession, account_id: uuid.UUID) -> int:
    stmt = select(func.coalesce(func.sum(LedgerPosting.amount), 0)).where(
        LedgerPosting.account_id == account_id
    )
    result = await db.execute(stmt)
    return int(result.scalar_one())


async def create_account(db: AsyncSession, payload: AccountCreate) -> Account:
    existing = await db.execute(select(Account).where(Account.code == payload.code))
    if existing.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Account with code '{payload.code}' already exists.",
        )

    account = Account(
        code=payload.code,
        name=payload.name,
        account_type=payload.account_type,
        currency=payload.currency,
        allow_negative=payload.allow_negative,
    )
    db.add(account)
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Account code conflict.",
        ) from exc
    await db.refresh(account)
    return account


async def _get_entry_by_idempotency_key(
    db: AsyncSession, idempotency_key: str
) -> JournalEntry | None:
    stmt = select(JournalEntry).where(JournalEntry.idempotency_key == idempotency_key)
    result = await db.execute(stmt)
    return result.scalar_one_or_none()


async def post_journal_entry(
    db: AsyncSession,
    payload: JournalEntryCreate,
    *,
    reversed_entry_id: uuid.UUID | None = None,
) -> JournalEntry:
    # 1. Fast idempotency check
    existing_entry = await _get_entry_by_idempotency_key(db, payload.idempotency_key)
    if existing_entry is not None:
        return existing_entry

    # 2. Aggregate signed deltas per account
    deltas_by_account: dict[uuid.UUID, int] = {}
    for leg in payload.postings:
        signed = _to_signed_amount(leg.direction, leg.amount)
        deltas_by_account[leg.account_id] = deltas_by_account.get(leg.account_id, 0) + signed

    # Zero-sum invariant check across the whole journal entry
    if sum(deltas_by_account.values()) != 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Journal entry must balance: total debits must equal total credits.",
        )

    # 3. Lock accounts in deterministic UUID order to prevent deadlocks
    sorted_ids = sorted(deltas_by_account.keys())
    stmt = (
        select(Account)
        .where(Account.id.in_(sorted_ids))
        .order_by(Account.id.asc())
        .with_for_update()
    )
    result = await db.execute(stmt)
    locked_accounts = {acc.id: acc for acc in result.scalars().all()}

    if len(locked_accounts) != len(sorted_ids):
        missing = set(sorted_ids) - set(locked_accounts.keys())
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Accounts not found: {[str(m) for m in missing]}",
        )

    # Validate currency consistency and account status
    currencies = {acc.currency for acc in locked_accounts.values()}
    if len(currencies) != 1:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="All postings in a single journal entry must share the same currency.",
        )
    entry_currency = next(iter(currencies))

    for acc_id, acc in locked_accounts.items():
        if acc.status != AccountStatus.ACTIVE:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Account '{acc.code}' is {acc.status.value} and cannot accept postings.",
            )

        current_balance = await get_account_balance(db, acc_id)
        projected_balance = current_balance + deltas_by_account[acc_id]

        # Enforce non-negative balance rule when configured
        if not acc.allow_negative and projected_balance < 0:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Insufficient funds or balance limit exceeded on account '{acc.code}'.",
            )

    # 4. Create JournalEntry + append-only LedgerPostings atomically
    entry = JournalEntry(
        idempotency_key=payload.idempotency_key,
        reference_id=payload.reference_id,
        description=payload.description,
        reversed_entry_id=reversed_entry_id,
        metadata_json=payload.metadata,
    )
    db.add(entry)
    await db.flush()

    for leg in payload.postings:
        posting = LedgerPosting(
            journal_entry_id=entry.id,
            account_id=leg.account_id,
            amount=_to_signed_amount(leg.direction, leg.amount),
            currency=entry_currency,
        )
        db.add(posting)

    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        # Handle race condition on idempotency_key or reversed_entry_id
        race_entry = await _get_entry_by_idempotency_key(db, payload.idempotency_key)
        if race_entry is not None:
            return race_entry
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Ledger integrity conflict (possible duplicate reversal or idempotency key).",
        ) from exc

    await db.refresh(entry)
    return entry


async def post_transfer(db: AsyncSession, payload: TransferCreate) -> JournalEntry:
    if payload.source_account_id == payload.destination_account_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Source and destination accounts must be different.",
        )

    # Credit source (reduces asset/liability balance) and debit destination
    entry_payload = JournalEntryCreate(
        idempotency_key=payload.idempotency_key,
        description=payload.description,
        reference_id=payload.reference_id,
        metadata={**payload.metadata, "transfer_type": "direct"},
        postings=[
            {"account_id": payload.source_account_id, "direction": PostingDirection.CREDIT, "amount": payload.amount},
            {"account_id": payload.destination_account_id, "direction": PostingDirection.DEBIT, "amount": payload.amount},
        ],
    )
    return await post_journal_entry(db, entry_payload)


async def reverse_journal_entry(
    db: AsyncSession, entry_id: uuid.UUID, payload: ReversalCreate
) -> JournalEntry:
    existing_reversal_key = await _get_entry_by_idempotency_key(db, payload.idempotency_key)
    if existing_reversal_key is not None:
        return existing_reversal_key

    stmt = select(JournalEntry).where(JournalEntry.id == entry_id)
    result = await db.execute(stmt)
    original = result.scalar_one_or_none()
    if original is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Original journal entry not found.",
        )

    # Check if already reversed
    already_reversed = await db.execute(
        select(JournalEntry).where(JournalEntry.reversed_entry_id == entry_id)
    )
    if already_reversed.scalar_one_or_none() is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Journal entry has already been reversed.",
        )

    reversed_legs = []
    for p in original.postings:
        opposite_dir = (
            PostingDirection.CREDIT if p.amount > 0 else PostingDirection.DEBIT
        )
        reversed_legs.append(
            {
                "account_id": p.account_id,
                "direction": opposite_dir,
                "amount": abs(p.amount),
            }
        )

    reversal_payload = JournalEntryCreate(
        idempotency_key=payload.idempotency_key,
        description=f"{payload.reason} (reverses {original.id})",
        reference_id=original.reference_id,
        metadata={"reversed_from": str(original.id)},
        postings=reversed_legs,
    )
    return await post_journal_entry(db, reversal_payload, reversed_entry_id=original.id)