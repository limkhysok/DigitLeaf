from typing import Optional
from datetime import datetime
from sqlalchemy.ext.asyncio import AsyncSession
from sqlmodel import select, col, func
from app.domains.farmers.models import MemberFarmer, Represent
from app.domains.farmer_contract.models import MfConYear
from app.domains.farmers.schemas import RepresentPublic
from app.core.config import cambodia_now


def _current_year() -> int:
    return cambodia_now().year


def _active_join(year: int):
    return (col(MfConYear.mf_id) == col(MemberFarmer.mf_id)) & (MfConYear.year == year)


async def get_represents(session: AsyncSession) -> list[RepresentPublic]:
    year = _current_year()
    result = await session.execute(
        select(
            col(Represent.represent_id),
            Represent.represent_name,
            func.count(col(MemberFarmer.mf_id)).label("farmer_count"),
        )
        .join(MemberFarmer, col(MemberFarmer.represent) == col(Represent.represent_id))
        .join(MfConYear, _active_join(year))
        .where(Represent.do_not_show == 0)
        .group_by(col(Represent.represent_id), Represent.represent_name)
        .order_by(Represent.represent_name)
    )
    rows = result.all()
    return [
        RepresentPublic(represent_id=r[0], represent_name=r[1], farmer_count=r[2])
        for r in rows
    ]


async def search_member_farmer(
    session: AsyncSession,
    name: Optional[str] = None,
    identity_card: Optional[str] = None,
) -> Optional[tuple[MemberFarmer, Optional[str]]]:
    year = _current_year()
    base = (
        select(MemberFarmer, Represent.represent_name)
        .join(MfConYear, _active_join(year))
        .outerjoin(Represent, col(Represent.represent_id) == col(MemberFarmer.represent))
    )
    if identity_card:
        result = await session.execute(base.where(func.lower(MemberFarmer.mf_code) == identity_card.lower()))
        row = result.first()
        if row:
            return row  # type: ignore[return-value]
    if name:
        result = await session.execute(base.where(func.lower(MemberFarmer.name) == name.lower()))
        return result.first()  # type: ignore[return-value]
    return None


async def query_member_farmers(
    session: AsyncSession,
    query: str,
    represent_id: Optional[int] = None,
    skip: int = 0,
    limit: int = 10,
) -> list[tuple[MemberFarmer, Optional[str]]]:
    year = _current_year()
    stmt = (
        select(MemberFarmer, Represent.represent_name)
        .join(MfConYear, _active_join(year))
        .outerjoin(Represent, col(Represent.represent_id) == col(MemberFarmer.represent))
        .where(
            col(MemberFarmer.name).ilike(f"%{query}%") | col(MemberFarmer.mf_code).ilike(f"%{query}%")
        )
        .distinct()
        .order_by(col(MemberFarmer.mf_id))
    )
    if represent_id is not None:
        stmt = stmt.where(MemberFarmer.represent == represent_id)
    result = await session.execute(stmt.offset(skip).limit(limit))
    return list(result.all())  # type: ignore[return-value]
