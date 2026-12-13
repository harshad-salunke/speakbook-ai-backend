"""Routes for demo data on the owner's current business (see app/dummy/__init__.py).

GET  /v1/dummy        → {supported, persona, filled, added_at}
POST /v1/dummy/fill   → adds ~30 days of demo data (Kirana / Tailor / Contractor), once
POST /v1/dummy/clear  → removes it again
Scoped to the caller's own business (get_business); nothing here touches another business.
"""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app import dummy
from app.core.security import CurrentUser, get_business, get_current_user
from app.db import get_db
from app.models import Business
from app.services.sheets import SheetError

router = APIRouter(prefix="/v1/dummy")


@router.get("")
async def dummy_status(biz: Business = Depends(get_business)):
    return dummy.status(biz)


@router.post("/fill")
async def dummy_fill(user: CurrentUser = Depends(get_current_user), biz: Business = Depends(get_business),
                     db: AsyncSession = Depends(get_db)):
    try:
        return await dummy.fill(db, biz, user.id)
    except SheetError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/clear")
async def dummy_clear(biz: Business = Depends(get_business), db: AsyncSession = Depends(get_db)):
    return await dummy.clear(db, biz)
