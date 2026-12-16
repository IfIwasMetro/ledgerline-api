from fastapi import FastAPI
from sqlalchemy import text

from app.api.routes.ledger import router as ledger_router
from app.core.config import settings
from app.core.db import AsyncSessionLocal

app = FastAPI(title=settings.app_name, version="0.1.0")
app.include_router(ledger_router)


@app.get("/health")
async def health_check() -> dict[str, str]:
    async with AsyncSessionLocal() as session:
        await session.execute(text("SELECT 1"))
    return {"status": "ok", "service": settings.app_name}