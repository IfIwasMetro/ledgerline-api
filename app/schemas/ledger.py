import uuid
from datetime import datetime
from enum import Enum
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.ledger import AccountStatus, AccountType


class PostingDirection(str, Enum):
    DEBIT = "debit"
    CREDIT = "credit"


class AccountCreate(BaseModel):
    code: str = Field(..., min_length=2, max_length=32, examples=["ASSET_CASH_NGN"])
    name: str = Field(..., min_length=2, max_length=120, examples=["Operating Cash NGN"])
    account_type: AccountType
    currency: str = Field(..., min_length=3, max_length=3, examples=["NGN"])
    allow_negative: bool = False

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, value: str) -> str:
        return value.upper()


class AccountResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    code: str
    name: str
    account_type: AccountType
    currency: str
    allow_negative: bool
    status: AccountStatus
    balance: int = 0
    created_at: datetime


class PostingLegInput(BaseModel):
    account_id: uuid.UUID
    direction: PostingDirection
    # Minor currency units (e.g., kobo or cents); must be strictly positive
    amount: int = Field(..., gt=0)


class JournalEntryCreate(BaseModel):
    idempotency_key: str = Field(..., min_length=4, max_length=128)
    description: str = Field(..., min_length=1, max_length=500)
    reference_id: str | None = Field(default=None, max_length=128)
    metadata: dict = Field(default_factory=dict)
    postings: list[PostingLegInput] = Field(..., min_length=2)


class TransferCreate(BaseModel):
    idempotency_key: str = Field(..., min_length=4, max_length=128)
    source_account_id: uuid.UUID
    destination_account_id: uuid.UUID
    amount: int = Field(..., gt=0)
    description: str = Field(default="Account transfer", max_length=500)
    reference_id: str | None = Field(default=None, max_length=128)
    metadata: dict = Field(default_factory=dict)


class ReversalCreate(BaseModel):
    idempotency_key: str = Field(..., min_length=4, max_length=128)
    reason: str = Field(default="Reversal entry", max_length=500)


class PostingResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    account_id: uuid.UUID
    amount: int
    currency: str
    created_at: datetime


class JournalEntryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    idempotency_key: str
    reference_id: str | None
    description: str
    reversed_entry_id: uuid.UUID | None
    metadata_json: dict
    posted_at: datetime
    postings: list[PostingResponse]