import asyncio
import uuid
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.config import settings
from app.core.db import get_db
from app.main import app


@pytest.fixture(autouse=True)
async def ledger_test_db():
    """Create a fresh async engine per test loop, truncate tables, and override get_db."""
    test_engine = create_async_engine(settings.database_url, echo=False, pool_pre_ping=False)
    TestSessionLocal = async_sessionmaker(
        bind=test_engine, class_=AsyncSession, expire_on_commit=False
    )

    async with TestSessionLocal() as session:
        await session.execute(
            text("TRUNCATE TABLE ledger_postings, journal_entries, accounts CASCADE;")
        )
        await session.commit()

    async def _override_get_db():
        async with TestSessionLocal() as session:
            yield session

    app.dependency_overrides[get_db] = _override_get_db
    try:
        yield TestSessionLocal
    finally:
        app.dependency_overrides.clear()
        await test_engine.dispose()


async def _create_account(
    client: AsyncClient,
    code: str,
    account_type: str,
    currency: str = "NGN",
    allow_negative: bool = False,
) -> dict:
    resp = await client.post(
        "/v1/accounts",
        json={
            "code": code,
            "name": f"Test {code}",
            "account_type": account_type,
            "currency": currency,
            "allow_negative": allow_negative,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_balanced_journal_entry_and_balances():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        funding_src = await _create_account(
            client, "EQ_CAPITAL", "equity", "NGN", allow_negative=True
        )
        wallet_a = await _create_account(client, "AST_WALLET_A", "asset", "NGN")

        # Fund Wallet A with 100,000 kobo (1,000 NGN):
        # Credit equity (-100,000) and debit asset (+100,000) -> net sum = 0
        resp = await client.post(
            "/v1/journal-entries",
            json={
                "idempotency_key": f"seed-{uuid.uuid4()}",
                "description": "Initial wallet funding",
                "postings": [
                    {
                        "account_id": funding_src["id"],
                        "direction": "credit",
                        "amount": 100_000,
                    },
                    {
                        "account_id": wallet_a["id"],
                        "direction": "debit",
                        "amount": 100_000,
                    },
                ],
            },
        )
        assert resp.status_code == 201, resp.text

        acc_a = (await client.get(f"/v1/accounts/{wallet_a['id']}")).json()
        assert acc_a["balance"] == 100_000


@pytest.mark.asyncio
async def test_rejects_unbalanced_journal_entry():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        a = await _create_account(client, "AST_1", "asset", "NGN", allow_negative=True)
        b = await _create_account(client, "AST_2", "asset", "NGN", allow_negative=True)

        resp = await client.post(
            "/v1/journal-entries",
            json={
                "idempotency_key": f"unbalanced-{uuid.uuid4()}",
                "description": "Broken entry",
                "postings": [
                    {"account_id": a["id"], "direction": "debit", "amount": 5_000},
                    {"account_id": b["id"], "direction": "credit", "amount": 4_500},
                ],
            },
        )
        assert resp.status_code == 422


@pytest.mark.asyncio
async def test_idempotent_transfer_replay():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        src = await _create_account(client, "SRC_WALLET", "asset", "NGN", allow_negative=True)
        dst = await _create_account(client, "DST_WALLET", "asset", "NGN")

        # Seed source with 50,000
        await client.post(
            "/v1/journal-entries",
            json={
                "idempotency_key": f"init-{uuid.uuid4()}",
                "description": "Seed source",
                "postings": [
                    {"account_id": src["id"], "direction": "debit", "amount": 50_000},
                    {"account_id": dst["id"], "direction": "credit", "amount": 50_000},
                ],
            },
        )

        idem_key = f"transfer-{uuid.uuid4()}"
        payload = {
            "idempotency_key": idem_key,
            "source_account_id": src["id"],
            "destination_account_id": dst["id"],
            "amount": 15_000,
            "description": "Payout transfer",
        }

        r1 = await client.post("/v1/transfers", json=payload)
        r2 = await client.post("/v1/transfers", json=payload)

        assert r1.status_code == 201
        assert r2.status_code == 201
        assert r1.json()["id"] == r2.json()["id"]

        # Destination should have only 15,000 added (not 30,000)
        dst_state = (await client.get(f"/v1/accounts/{dst['id']}")).json()
        assert dst_state["balance"] == 15_000


@pytest.mark.asyncio
async def test_reversal_and_double_reversal_protection():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        src = await _create_account(client, "REV_SRC", "asset", "NGN", allow_negative=True)
        dst = await _create_account(client, "REV_DST", "asset", "NGN")

        tx = await client.post(
            "/v1/transfers",
            json={
                "idempotency_key": f"tx-{uuid.uuid4()}",
                "source_account_id": src["id"],
                "destination_account_id": dst["id"],
                "amount": 20_000,
                "description": "Charge",
            },
        )
        assert tx.status_code == 201
        entry_id = tx.json()["id"]

        rev1 = await client.post(
            f"/v1/journal-entries/{entry_id}/reverse",
            json={"idempotency_key": f"rev1-{uuid.uuid4()}", "reason": "Refund"},
        )
        assert rev1.status_code == 201
        assert rev1.json()["reversed_entry_id"] == entry_id

        dst_after_rev = (await client.get(f"/v1/accounts/{dst['id']}")).json()
        assert dst_after_rev["balance"] == 0

        # Second reversal of the same entry must be rejected
        rev2 = await client.post(
            f"/v1/journal-entries/{entry_id}/reverse",
            json={"idempotency_key": f"rev2-{uuid.uuid4()}", "reason": "Duplicate refund"},
        )
        assert rev2.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_transfers_prevent_overspend():
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        asset_src = await _create_account(
            client, "ASSET_POOL", "asset", "NGN", allow_negative=False
        )
        asset_dst = await _create_account(
            client, "ASSET_OUT", "asset", "NGN", allow_negative=True
        )
        eq = await _create_account(client, "EQ_POOL", "equity", "NGN", allow_negative=True)

        await client.post(
            "/v1/journal-entries",
            json={
                "idempotency_key": f"fund-pool-{uuid.uuid4()}",
                "description": "Fund pool with 10,000",
                "postings": [
                    {"account_id": eq["id"], "direction": "credit", "amount": 10_000},
                    {"account_id": asset_src["id"], "direction": "debit", "amount": 10_000},
                ],
            },
        )

        async def attempt_6k_transfer(idx: int):
            return await client.post(
                "/v1/transfers",
                json={
                    "idempotency_key": f"race-{idx}-{uuid.uuid4()}",
                    "source_account_id": asset_src["id"],
                    "destination_account_id": asset_dst["id"],
                    "amount": 6_000,
                    "description": f"Concurrent draw {idx}",
                },
            )

        responses = await asyncio.gather(*(attempt_6k_transfer(i) for i in range(3)))
        statuses = [r.status_code for r in responses]

        # At most ONE 6,000 transfer can succeed from a 10,000 pool without going negative
        assert statuses.count(201) == 1
        assert statuses.count(422) == 2

        final_src = (await client.get(f"/v1/accounts/{asset_src['id']}")).json()
        assert final_src["balance"] == 4_000
        