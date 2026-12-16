import uuid
from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models.ledger import Account, JournalEntry, LedgerPosting
from app.schemas.ledger import (
    AccountCreate,
    AccountResponse,
    JournalEntryCreate,
    JournalEntryResponse,
    PostingResponse,
    ReversalCreate,
    TransferCreate,
)
from app.services.ledger_service import (
    create_account,
    get_account_balance,
    post_journal_entry,
    post_transfer,
    reverse_journal_entry,
)

router = APIRouter(prefix="/v1", tags=["Ledger"])


@router.post("/accounts", response_model=AccountResponse, status_code=status.HTTP_201_CREATED)
async def create_ledger_account(
    payload: AccountCreate, db: AsyncSession = Depends(get_db)
) -> AccountResponse:
    account = await create_account(db, payload)
    balance = await get_account_balance(db, account.id)
    return AccountResponse.model_validate({**account.__dict__, "balance": balance})


@router.get("/accounts/{account_id}", response_model=AccountResponse)
async def read_ledger_account(
    account_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> AccountResponse:
    result = await db.execute(select(Account).where(Account.id == account_id))
    account = result.scalar_one_or_none()
    if account is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Account not found.")
    balance = await get_account_balance(db, account.id)
    return AccountResponse.model_validate({**account.__dict__, "balance": balance})


@router.get("/accounts/{account_id}/postings", response_model=list[PostingResponse])
async def list_account_postings(
    account_id: uuid.UUID,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> list[PostingResponse]:
    stmt = (
        select(LedgerPosting)
        .where(LedgerPosting.account_id == account_id)
        .order_by(LedgerPosting.created_at.desc())
        .limit(limit)
        .offset(offset)
    )
    result = await db.execute(stmt)
    return [PostingResponse.model_validate(row) for row in result.scalars().all()]


@router.post(
    "/journal-entries",
    response_model=JournalEntryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_journal_entry(
    payload: JournalEntryCreate, db: AsyncSession = Depends(get_db)
) -> JournalEntryResponse:
    entry = await post_journal_entry(db, payload)
    return JournalEntryResponse.model_validate(entry)


@router.post(
    "/transfers",
    response_model=JournalEntryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_transfer(
    payload: TransferCreate, db: AsyncSession = Depends(get_db)
) -> JournalEntryResponse:
    entry = await post_transfer(db, payload)
    return JournalEntryResponse.model_validate(entry)


@router.post(
    "/journal-entries/{entry_id}/reverse",
    response_model=JournalEntryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def reverse_entry(
    entry_id: uuid.UUID, payload: ReversalCreate, db: AsyncSession = Depends(get_db)
) -> JournalEntryResponse:
    entry = await reverse_journal_entry(db, entry_id, payload)
    return JournalEntryResponse.model_validate(entry)


@router.get("/journal-entries/{entry_id}", response_model=JournalEntryResponse)
async def read_journal_entry(
    entry_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> JournalEntryResponse:
    result = await db.execute(select(JournalEntry).where(JournalEntry.id == entry_id))
    entry = result.scalar_one_or_none()
    if entry is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Journal entry not found."
        )
    return JournalEntryResponse.model_validate(entry)