import asyncio
from typing import Any, List, Literal, Optional, Tuple
from datetime import date
from sqlalchemy import delete as sa_delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from sqlmodel import select, func, col
from .models import TobaccoPurchase, TobaccoPurchaseDetail, Purchaser, Region, Oven, Tobacco
from app.domains.sack_registration.models import SackRegistration
from app.domains.farmers.models import Represent, MemberFarmer
from app.domains.farmer_contract.models import MfConYear
from app.domains.tobacco_repay.models.t_contract import TContract
from app.domains.tobacco_repay.models.t_contract_repay import TContractRepay
from app.domains.tobacco_repay.crud import generate_repay_num, get_repay_detail
from app.domains.tobacco_repay.schemas import RepayHistoryDetail
from .schemas import Purchase, PurchaseCreate, PurchaseUpdate, VendorItem, PurchaseDetailCreate, PurchaseDetailUpdate, PurchaseReturnCreate, PurchaseCreateResponse
from app.domains.audit import crud as audit_crud
from datetime import datetime

from app.core.config import cambodia_now
from app.db.pg import lock_until_commit, text_to_int


async def generate_invoice_num(db: AsyncSession) -> str:
    # Format: TP + DDMMYY + "-" + 2-digit daily sequence (e.g. TP200626-01).
    # Same key for every caller, so concurrent requests queue here until the
    # one ahead commits; the unique index stays as the backstop.
    await lock_until_commit(db, "invoice_num")
    today = cambodia_now().date()
    prefix = f"TP{today.strftime('%d%m%y')}-"
    last_num = await db.scalar(
        select(TobaccoPurchase.invoice_num)
        .where(col(TobaccoPurchase.invoice_num).like(f"{prefix}%"))
        .order_by(col(TobaccoPurchase.invoice_num).desc())
        .limit(1)
    )
    seq = int(last_num.split("-")[-1]) + 1 if last_num else 1
    return f"{prefix}{seq:02d}"


async def get_vendor_available_sack_kg(
    db: AsyncSession, vendor_id: int, *, for_update: bool = False, exclude_tpd_id: Optional[int] = None
) -> float:
    """Available sack = SUM(all registrations) - SUM(purchase details where farmer_own_sack=0).
    Sack registration records are never mutated; quota is computed dynamically.

    for_update=True locks the vendor's quota so concurrent purchase submissions
    for the same vendor serialize instead of both reading the same stale "available"
    total and overselling the quota. Only pass True from inside the same transaction
    that goes on to insert the new detail rows (i.e. the validation path) — never for
    plain read-only display queries, since the lock would hold until that request's
    transaction ends.

    exclude_tpd_id excludes one detail row's own contribution from the "used" sum —
    needed when re-validating that same row's new sack_in_kg/farmer_own_sack value
    against the quota, so it isn't double-counted against itself.
    """
    registered_query = (
        select(func.coalesce(func.sum(SackRegistration.sack_in_kg), 0.0))
        .where(SackRegistration.farmer_id == vendor_id)
    )
    used_query = (
        select(func.coalesce(func.sum(TobaccoPurchaseDetail.sack_in_kg), 0.0))
        .join(TobaccoPurchase, col(TobaccoPurchaseDetail.m_id) == col(TobaccoPurchase.tp_id))
        .where(col(TobaccoPurchase.vendor_id) == str(vendor_id))
        .where(col(TobaccoPurchaseDetail.farmer_own_sack) == 0)
    )
    if exclude_tpd_id is not None:
        used_query = used_query.where(col(TobaccoPurchaseDetail.tpd_id) != exclude_tpd_id)
    if for_update:
        await lock_until_commit(db, f"sack_quota:{vendor_id}")
        # Also hold the registrations, so none is edited or deleted mid-check.
        await db.execute(
            select(SackRegistration.id).where(SackRegistration.farmer_id == vendor_id).with_for_update()
        )

    registered_total = float((await db.execute(registered_query)).scalar() or 0.0)
    used_total = float((await db.execute(used_query)).scalar() or 0.0)

    return max(0.0, round(registered_total - used_total, 3))


async def _clear_existing_details(db: AsyncSession, tp_id: int) -> None:
    old_result = await db.execute(
        select(TobaccoPurchaseDetail).where(TobaccoPurchaseDetail.m_id == tp_id)
    )
    for d in old_result.scalars().all():
        db.expunge(d)
    await db.execute(
        sa_delete(TobaccoPurchaseDetail).where(col(TobaccoPurchaseDetail.m_id) == tp_id)
    )
    await db.flush()


def _process_detail_picture(picture: Optional[str]) -> Optional[str]:
    """Process detail picture: decode/compress Base64 into WebP, or extract path from existing URLs."""
    if not picture:
        return None

    if picture.startswith("data:image/"):
        import base64
        import uuid
        import os
        import io
        from PIL import Image, ImageOps
        from loguru import logger
        try:
            _, data_str = picture.split(";base64,")
            file_data = base64.b64decode(data_str)
            
            # Open the image using Pillow
            img = Image.open(io.BytesIO(file_data))
            
            # Fix EXIF orientation (auto-rotation from mobile cameras)
            img = ImageOps.exif_transpose(img)
            
            # Convert to RGB color space if it is in RGBA/palette modes
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGB")
            
            # Crop to a perfect 1:1 square, scaling down if it exceeds 1024px
            max_dim = 1024
            size = min(img.width, img.height, max_dim)
            img = ImageOps.fit(img, (size, size), Image.Resampling.LANCZOS)
            
            # Get year and month based on Cambodia TZ to partition subdirectories
            now = cambodia_now()
            year_str = now.strftime("%Y")
            month_str = now.strftime("%m")
            
            # Ensure subdirectory structure exists (e.g. uploads/2026/05)
            subfolder_path = os.path.join("uploads", year_str, month_str)
            os.makedirs(subfolder_path, exist_ok=True)
            
            # Save as WebP with 85% quality and compression optimization
            filename = f"tobacco_detail_{uuid.uuid4().hex}.webp"
            filepath = os.path.join(subfolder_path, filename)
            img.save(filepath, "WEBP", quality=85, optimize=True)

            # Database stores the relative path from the uploads directory
            return f"{year_str}/{month_str}/{filename}"
        except Exception as e:
            logger.error(f"Failed to process and compress uploaded image: {e}")
            # Surface as a validation error instead of silently dropping the photo —
            # otherwise the purchase saves successfully with no image and no feedback.
            raise ValueError("Failed to process uploaded image. Please try a different photo.") from e
    else:
        # If it's an existing image, extract the relative path starting after "uploads/"
        # to support both flat legacy filenames and partitioned subdirectory paths
        if "/uploads/" in picture:
            return picture.split("/uploads/")[-1]
        else:
            return picture


def _compute_net(detail_in: PurchaseDetailCreate) -> float:
    return max(0.0,
        (detail_in.gross_weight or 0)
        - (detail_in.remork_in_kg or 0)
        - (detail_in.sack_in_kg or 0)
    )


def _compute_purchase_totals(
    details: List[PurchaseDetailCreate],
) -> Tuple[float, float, float]:
    """Returns (total_net_weight, grand_total, new_sack_total)."""
    total_net_weight = 0.0
    grand_total = 0.0
    new_sack_total = 0.0
    for detail_in in details:
        net = _compute_net(detail_in)
        # Round per-line before accumulating so the header total matches
        # sum(detail.qty) — _build_detail rounds each line's qty the same way.
        total_net_weight += round(net, 3)
        grand_total += round(net * (detail_in.price or 0), 2)
        if not detail_in.farmer_own_sack:
            new_sack_total += detail_in.sack_in_kg or 0
    return total_net_weight, grand_total, new_sack_total


async def _validate_sack_quota(
    db: AsyncSession,
    vendor_id: Any,
    new_sack_total: float,
    *,
    exclude_tpd_id: Optional[int] = None,
) -> None:
    if not (vendor_id and str(vendor_id).isdigit() and new_sack_total > 1e-9):
        return
    available = await get_vendor_available_sack_kg(
        db, int(vendor_id), for_update=True, exclude_tpd_id=exclude_tpd_id
    )
    if new_sack_total > available + 1e-9:
        raise ValueError(
            f"Insufficient sack stock: need {new_sack_total:.3f} kg but only "
            f"{available:.3f} kg available. "
            "Tick 'Own Sack' for items where the farmer brings their own sack."
        )


async def _build_detail(
    detail_in: PurchaseDetailCreate,
    invoice_num: str,
    tp_id: int,
    user_name: str,
    ip_address: str,
) -> TobaccoPurchaseDetail:
    net = _compute_net(detail_in)
    total_amount = round(net * (detail_in.price or 0), 2)
    # Image decode/resize/save is CPU+disk bound — run off the event loop so one
    # upload doesn't stall every other request being served by this worker.
    picture_val = await asyncio.to_thread(_process_detail_picture, detail_in.picture)
    detail_data = detail_in.model_dump(exclude={"invoice_num", "m_id", "picture"}, exclude_none=True)
    if picture_val:
        detail_data["picture"] = picture_val
    return TobaccoPurchaseDetail(
        **detail_data,
        invoice_num=invoice_num,
        m_id=tp_id,
        qty=round(net, 3),
        user=user_name,
        ip_address=ip_address,
        do_date=cambodia_now(),
        total_amount=total_amount,
    )


async def _sync_purchase_details(
    db: AsyncSession,
    db_obj: TobaccoPurchase,
    details: List[PurchaseDetailCreate],
    user_name: str,
    ip_address: str,
    delete_existing: bool = False,
) -> None:
    assert db_obj.tp_id is not None
    tp_id: int = db_obj.tp_id
    if delete_existing:
        await _clear_existing_details(db, tp_id)

    # Compute totals before inserting so the validation query runs against
    # a clean DB state (old details already flushed away).
    total_net_weight, grand_total, new_sack_total = _compute_purchase_totals(details)
    await _validate_sack_quota(db, db_obj.vendor_id, new_sack_total)

    built_details = await asyncio.gather(
        *(_build_detail(detail_in, db_obj.invoice_num, tp_id, user_name, ip_address) for detail_in in details)
    )
    for detail in built_details:
        db.add(detail)

    db_obj.total_net_weight = round(total_net_weight, 3)
    db_obj.grand_total = round(grand_total, 2)


async def _get_contract_repaid_qty(db: AsyncSession, con_id: int) -> float:
    query = select(func.coalesce(func.sum(TContractRepay.qty_repay), 0.0)).where(
        col(TContractRepay.con_id) == con_id
    )
    return float((await db.execute(query)).scalar() or 0.0)


async def _validate_repay_quota(
    db: AsyncSession,
    returns: List[PurchaseReturnCreate],
) -> dict[int, TContract]:
    """Validates each contract exists and that the requested repay amounts don't
    exceed what's left on it. Requested amounts are summed per contract first
    since a single submission can repay the same contract across multiple rows.

    Locks each contract row (with_for_update) so concurrent submissions against
    the same contract serialize instead of both reading the same stale
    "remaining" total and over-repaying it — mirrors _validate_sack_quota.
    Returns the locked contracts keyed by con_id so the caller can reuse them
    without a second, unlocked fetch.
    """
    requested_by_contract: dict[int, float] = {}
    for return_in in returns:
        if return_in.qty_repay <= 0:
            raise ValueError("Repay quantity must be greater than zero")
        requested_by_contract[return_in.con_id] = (
            requested_by_contract.get(return_in.con_id, 0.0) + return_in.qty_repay
        )

    contracts: dict[int, TContract] = {}
    for con_id, requested_total in requested_by_contract.items():
        contract = (
            await db.execute(select(TContract).where(TContract.con_id == con_id).with_for_update())
        ).scalar_one_or_none()
        if not contract:
            raise ValueError(f"Contract id {con_id} not found")
        contracts[con_id] = contract

        if contract.qty is not None:
            already_repaid = await _get_contract_repaid_qty(db, con_id)
            remaining = contract.qty - already_repaid
            if requested_total > remaining + 1e-9:
                raise ValueError(
                    f"Repay amount exceeds remaining quota for contract {contract.con_num}: "
                    f"requested {requested_total:.3f} kg but only {max(0.0, remaining):.3f} kg left."
                )

    return contracts


async def _sync_purchase_returns(
    db: AsyncSession,
    returns: Optional[List[PurchaseReturnCreate]],
    tp_date: date,
    oven: Optional[int],
    tp_note: Optional[str],
    user_name: str,
    ip_address: str,
) -> List[int]:
    """Persist tobacco repay entries. These are standalone t_contract_repay rows
    (no FK to tobacco_purchase) so they can be created with or without an
    accompanying purchase invoice. Each repay num must be generated and flushed
    one at a time so the next sequence read sees the row just inserted in this
    same transaction. Returns the created repay_ids so callers can print receipts."""
    if not returns:
        return []
    contracts = await _validate_repay_quota(db, returns)
    repay_ids: List[int] = []
    for return_in in returns:
        contract = contracts[return_in.con_id]
        if contract.tobac_type is not None and return_in.tobac_type != contract.tobac_type:
            raise ValueError(
                f"Tobacco type mismatch for contract {contract.con_num}: "
                f"return specifies type {return_in.tobac_type} but contract is type {contract.tobac_type}"
            )
        repay_num = await generate_repay_num(db)
        repay_obj = TContractRepay(
            con_id=return_in.con_id,
            con_num=contract.con_num,
            f_id=contract.f_id,
            repay_num=repay_num,
            repay_date=tp_date,
            qty_repay=return_in.qty_repay,
            note=tp_note,
            oven=oven,
            user=user_name,
            do_date=cambodia_now(),
            ip_address=ip_address,
        )
        db.add(repay_obj)
        await db.flush()
        assert repay_obj.repay_id is not None
        repay_ids.append(repay_obj.repay_id)
    return repay_ids


async def _get_repay_details(db: AsyncSession, repay_ids: List[int]) -> List[RepayHistoryDetail]:
    details: List[RepayHistoryDetail] = []
    for repay_id in repay_ids:
        detail = await get_repay_detail(db, repay_id)
        if detail:
            details.append(RepayHistoryDetail(**detail))
    return details


async def create_purchase(
    db: AsyncSession,
    obj_in: PurchaseCreate,
    user_name: str,
    ip_address: str,
) -> PurchaseCreateResponse:
    if not obj_in.details:
        # No purchase items were submitted — this is a repay-only invoice, so we
        # don't touch tobacco_purchase / tobacco_purchase_detail at all (and don't
        # burn an invoice number). Only t_contract_repay rows are created.
        repay_ids = await _sync_purchase_returns(
            db, obj_in.returns, obj_in.tp_date, obj_in.oven, obj_in.tp_note, user_name, ip_address
        )
        await db.commit()
        return PurchaseCreateResponse(purchase=None, repays=await _get_repay_details(db, repay_ids))

    invoice_num = await generate_invoice_num(db)
    purchase_data = obj_in.model_dump(exclude={"details", "invoice_num", "returns"}, exclude_none=True)
    if "vendor_id" in purchase_data:
        purchase_data["vendor_id"] = str(purchase_data["vendor_id"])  # text column
    db_obj = TobaccoPurchase(
        **purchase_data,
        invoice_num=invoice_num,
        user=user_name,
        ip_address=ip_address,
        do_date=cambodia_now(),
    )
    db.add(db_obj)
    await db.flush()
    assert db_obj.tp_id is not None

    await _sync_purchase_details(db, db_obj, obj_in.details, user_name, ip_address)
    repay_ids = await _sync_purchase_returns(
        db, obj_in.returns, db_obj.tp_date, db_obj.oven, db_obj.tp_note, user_name, ip_address
    )

    await db.commit()
    db_purchase = await get_purchase(db, db_obj.tp_id)
    purchase = Purchase.model_validate(db_purchase) if db_purchase else None
    return PurchaseCreateResponse(purchase=purchase, repays=await _get_repay_details(db, repay_ids))


async def get_purchase(db: AsyncSession, tp_id: int) -> Optional[TobaccoPurchase]:
    result = await db.execute(
        select(TobaccoPurchase)
        .options(selectinload(TobaccoPurchase.details))  # type: ignore[arg-type]
        .options(selectinload(TobaccoPurchase.vendor))  # type: ignore[arg-type]
        .where(TobaccoPurchase.tp_id == tp_id)
    )
    return result.scalars().first()


async def get_purchase_details(db: AsyncSession, invoice_num: str) -> List[TobaccoPurchaseDetail]:
    result = await db.execute(
        select(TobaccoPurchaseDetail).where(TobaccoPurchaseDetail.invoice_num == invoice_num)
    )
    return list(result.scalars().all())


async def get_purchases(
    db: AsyncSession,
    skip: int = 0,
    limit: int = 20,
    search: Optional[str] = None,
    buyer: Optional[int] = None,
    region: Optional[int] = None,
    sort_grand_total: Optional[Literal["asc", "desc"]] = None,
    sort_net_weight: Optional[Literal["asc", "desc"]] = None,
) -> Tuple[List[Any], int]:
    current_year = cambodia_now().year

    # Correlated subquery replaces selectinload(details): one indexed COUNT per row
    # instead of fetching all detail columns (incl. picture paths) for the whole page.
    detail_count_subq = (
        select(func.count(col(TobaccoPurchaseDetail.tpd_id)))
        .where(col(TobaccoPurchaseDetail.m_id) == col(TobaccoPurchase.tp_id))
        .correlate(TobaccoPurchase)
        .scalar_subquery()
    )

    # A vendor can have multiple MfConYear rows for the same year (one per tobacco
    # type), so joining directly would fan out and duplicate purchase rows.
    #
    # vendor_id is a free-text legacy column (some rows are non-numeric, a couple
    # have leading zeros), so it goes through text_to_int() to compare with
    # MfConYear.mf_id. The id list is fetched once and reused by both the data
    # query and the count query.
    contracted_vendor_ids = (
        await db.execute(
            select(MfConYear.mf_id).distinct().where(MfConYear.year == current_year)
        )
    ).scalars().all()
    has_current_year_contract = text_to_int(TobaccoPurchase.vendor_id).in_(contracted_vendor_ids)

    # Data query: vendor_name from an outer join instead of a separate selectinload batch.
    # Annotated as Any because col(...).label(...) on Optional columns produces Label[Unknown]
    # in Pylance — the underlying SQLAlchemy expression is correct at runtime.
    data_base: Any = (  # pyright: ignore[reportUnknownVariableType]
        select(
            TobaccoPurchase,
            col(MemberFarmer.name).label("vendor_name"),  # type: ignore[arg-type]
            detail_count_subq.label("detail_count"),
        )
        .outerjoin(MemberFarmer, text_to_int(TobaccoPurchase.vendor_id) == col(MemberFarmer.mf_id))
        .where(has_current_year_contract)
    )

    # Count query: selects only tp_id — no correlated subqueries, no extra columns.
    count_base = (
        select(TobaccoPurchase.tp_id)
        .where(has_current_year_contract)
    )

    if search:
        search_filter = (
            col(TobaccoPurchase.invoice_num).icontains(search)
            | col(MemberFarmer.name).icontains(search)
            | col(Purchaser.p_name).icontains(search)
            | col(Purchaser.p_name_kh).icontains(search)
        )
        data_base = (
            data_base
            .outerjoin(Purchaser, col(TobaccoPurchase.buyer) == col(Purchaser.p_id))
            .where(search_filter)
        )
        count_base = (
            count_base
            .outerjoin(MemberFarmer, text_to_int(TobaccoPurchase.vendor_id) == col(MemberFarmer.mf_id))
            .outerjoin(Purchaser, col(TobaccoPurchase.buyer) == col(Purchaser.p_id))
            .where(search_filter)
        )

    if buyer is not None:
        data_base = data_base.where(col(TobaccoPurchase.buyer) == buyer)
        count_base = count_base.where(col(TobaccoPurchase.buyer) == buyer)

    if region is not None:
        data_base = data_base.where(col(TobaccoPurchase.region) == region)
        count_base = count_base.where(col(TobaccoPurchase.region) == region)

    total = await db.scalar(select(func.count()).select_from(count_base.subquery()))

    if sort_grand_total == "asc":
        order_col = col(TobaccoPurchase.grand_total).asc()
    elif sort_grand_total == "desc":
        order_col = col(TobaccoPurchase.grand_total).desc()
    elif sort_net_weight == "asc":
        order_col = col(TobaccoPurchase.total_net_weight).asc()
    elif sort_net_weight == "desc":
        order_col = col(TobaccoPurchase.total_net_weight).desc()
    else:
        order_col = col(TobaccoPurchase.tp_id).desc()

    result = await db.execute(data_base.order_by(order_col).offset(skip).limit(limit))
    return list(result.all()), total or 0



_DETAIL_TRACKED_FIELDS = [
    "tobacco_name", "gross_weight", "price", "remork_in_kg", "sack_in_kg",
    "farmer_own_sack", "closing", "buyer", "oven", "region", "picture",
    "qty", "total_amount",
]


async def _snapshot_details(db: AsyncSession, tp_id: int) -> list[dict[str, Any]]:
    result = await db.execute(
        select(TobaccoPurchaseDetail)
        .where(col(TobaccoPurchaseDetail.m_id) == tp_id)
        .order_by(col(TobaccoPurchaseDetail.tpd_id))
    )
    return [
        {field: getattr(d, field, None) for field in _DETAIL_TRACKED_FIELDS}
        for d in result.scalars().all()
    ]


def _format_detail_row(row: dict[str, Any]) -> str:
    return f"tobacco {row.get('tobacco_name')}, qty {row.get('qty')}kg, price {row.get('price')}"


async def _log_detail_changes(
    db: AsyncSession,
    *,
    page_name: str,
    tp_id: int,
    old_rows: list[dict[str, Any]],
    new_rows: list[dict[str, Any]],
    user_name: str,
    ip_address: str | None,
) -> None:
    for i in range(max(len(old_rows), len(new_rows))):
        old_row = old_rows[i] if i < len(old_rows) else None
        new_row = new_rows[i] if i < len(new_rows) else None
        line_no = i + 1
        if old_row is not None and new_row is not None:
            await audit_crud.log_field_changes(
                db,
                page_name=page_name,
                record_id=f"{tp_id} detail#{line_no}",
                old_values=old_row,
                new_values=new_row,
                user_name=user_name,
                ip_address=ip_address,
            )
        elif new_row is not None:
            await audit_crud.create_audit_log(
                session=db, endpoint=page_name, method="UPDATE",
                user=user_name, ip_address=ip_address,
                field_type=f"Added detail line #{line_no} (ID:{tp_id})",
                old_value="", new_value=_format_detail_row(new_row),
            )
        elif old_row is not None:
            await audit_crud.log_delete(
                db,
                page_name=page_name,
                record_id=f"{tp_id} detail#{line_no}",
                summary=_format_detail_row(old_row),
                user_name=user_name,
                ip_address=ip_address,
            )


async def update_purchase(
    db: AsyncSession,
    db_obj: TobaccoPurchase,
    obj_in: PurchaseUpdate,
    user_name: str,
    ip_address: str,
    page_name: str = "tobacco_purchase",
) -> Optional[TobaccoPurchase]:
    assert db_obj.tp_id is not None
    update_data = obj_in.model_dump(exclude_unset=True, exclude={"details", "vendor_id", "returns"}, exclude_none=True)

    tracked_fields = list(update_data.keys()) + ["total_net_weight", "grand_total"]
    old_values = {k: getattr(db_obj, k, None) for k in tracked_fields}

    old_detail_rows: list[dict[str, Any]] | None = None
    if obj_in.details is not None:
        old_detail_rows = await _snapshot_details(db, db_obj.tp_id)

    for key, value in update_data.items():
        setattr(db_obj, key, value)

    if obj_in.details is not None:
        await _sync_purchase_details(db, db_obj, obj_in.details, user_name, ip_address, delete_existing=True)

    if obj_in.returns is not None:
        await _sync_purchase_returns(
            db, obj_in.returns, db_obj.tp_date, db_obj.oven, db_obj.tp_note, user_name, ip_address
        )

    db_obj.edit_user = user_name
    db_obj.edit_ip_address = ip_address
    db_obj.edit_do_date = cambodia_now()

    db.add(db_obj)
    await db.commit()

    new_values = {k: getattr(db_obj, k, None) for k in tracked_fields}
    await audit_crud.log_field_changes(
        db,
        page_name=page_name,
        record_id=db_obj.tp_id,
        old_values=old_values,
        new_values=new_values,
        user_name=user_name,
        ip_address=ip_address,
    )

    if old_detail_rows is not None:
        new_detail_rows = await _snapshot_details(db, db_obj.tp_id)
        await _log_detail_changes(
            db,
            page_name=page_name,
            tp_id=db_obj.tp_id,
            old_rows=old_detail_rows,
            new_rows=new_detail_rows,
            user_name=user_name,
            ip_address=ip_address,
        )

    return await get_purchase(db, db_obj.tp_id)


async def delete_purchase(
    db: AsyncSession,
    tp_id: int,
    user_name: str,
    ip_address: str | None = None,
    page_name: str = "tobacco_purchase",
) -> bool:
    db_obj = await get_purchase(db, tp_id)
    if not db_obj:
        return False
    summary = f"Invoice {db_obj.invoice_num}, total {db_obj.grand_total}"
    await db.delete(db_obj)
    await audit_crud.log_delete(
        db,
        page_name=page_name,
        record_id=tp_id,
        summary=summary,
        user_name=user_name,
        ip_address=ip_address,
        commit=False,
    )
    await db.commit()
    return True


async def get_purchase_detail(db: AsyncSession, tp_id: int, tpd_id: int) -> Optional[TobaccoPurchaseDetail]:
    result = await db.execute(
        select(TobaccoPurchaseDetail).where(
            col(TobaccoPurchaseDetail.tpd_id) == tpd_id,
            col(TobaccoPurchaseDetail.m_id) == tp_id,
        )
    )
    return result.scalars().first()


async def _recompute_purchase_totals(db: AsyncSession, tp_id: int) -> Tuple[float, float]:
    """Re-sums qty/total_amount straight from the DB detail rows — these are already
    the authoritative stored net weight and line amount, so summing them is simpler
    and more correct than re-deriving totals from input payloads."""
    totals = (
        await db.execute(
            select(
                func.coalesce(func.sum(TobaccoPurchaseDetail.qty), 0.0),
                func.coalesce(func.sum(TobaccoPurchaseDetail.total_amount), 0.0),
            ).where(col(TobaccoPurchaseDetail.m_id) == tp_id)
        )
    ).one()
    return round(totals[0], 3), round(totals[1], 2)


async def update_purchase_detail(
    db: AsyncSession,
    db_parent: TobaccoPurchase,
    db_detail: TobaccoPurchaseDetail,
    obj_in: PurchaseDetailUpdate,
    user_name: str,
    ip_address: str,
    page_name: str = "tobacco_purchase",
) -> TobaccoPurchase:
    assert db_detail.tpd_id is not None and db_parent.tp_id is not None
    update_data = obj_in.model_dump(exclude_unset=True, exclude_none=True)

    old_values = {field: getattr(db_detail, field, None) for field in _DETAIL_TRACKED_FIELDS}

    for key, value in update_data.items():
        setattr(db_detail, key, value)

    if {"gross_weight", "remork_in_kg", "sack_in_kg", "price"} & update_data.keys():
        net = max(0.0,
            (db_detail.gross_weight or 0)
            - (db_detail.remork_in_kg or 0)
            - (db_detail.sack_in_kg or 0)
        )
        db_detail.qty = round(net, 3)
        db_detail.total_amount = round(net * (db_detail.price or 0), 2)

    if {"sack_in_kg", "farmer_own_sack"} & update_data.keys():
        new_sack_total = 0.0 if db_detail.farmer_own_sack else (db_detail.sack_in_kg or 0)
        await _validate_sack_quota(
            db, db_parent.vendor_id, new_sack_total, exclude_tpd_id=db_detail.tpd_id
        )

    db_detail.edit_user = user_name
    db_detail.edit_ip_address = ip_address
    db_detail.edit_do_date = cambodia_now()

    db.add(db_detail)
    await db.flush()

    db_parent.total_net_weight, db_parent.grand_total = await _recompute_purchase_totals(db, db_parent.tp_id)
    db.add(db_parent)
    await db.commit()

    new_values = {field: getattr(db_detail, field, None) for field in _DETAIL_TRACKED_FIELDS}
    await audit_crud.log_field_changes(
        db,
        page_name=page_name,
        record_id=f"{db_parent.tp_id} detail#{db_detail.tpd_id}",
        old_values=old_values,
        new_values=new_values,
        user_name=user_name,
        ip_address=ip_address,
    )

    purchase = await get_purchase(db, db_parent.tp_id)
    assert purchase is not None
    return purchase


async def delete_purchase_detail(
    db: AsyncSession,
    db_parent: TobaccoPurchase,
    db_detail: TobaccoPurchaseDetail,
    user_name: str,
    ip_address: Optional[str] = None,
    page_name: str = "tobacco_purchase",
) -> TobaccoPurchase:
    assert db_parent.tp_id is not None
    remaining = await db.scalar(
        select(func.count())
        .select_from(TobaccoPurchaseDetail)
        .where(col(TobaccoPurchaseDetail.m_id) == db_parent.tp_id)
    )
    if (remaining or 0) <= 1:
        raise ValueError("Cannot delete the last item on a purchase — delete the whole purchase instead.")

    summary = _format_detail_row({
        "tobacco_name": db_detail.tobacco_name, "qty": db_detail.qty, "price": db_detail.price,
    })
    await db.delete(db_detail)
    await db.flush()

    # No db.add(db_parent): it is already in the session, and add() would cascade
    # to the detail just deleted and raise.
    db_parent.total_net_weight, db_parent.grand_total = await _recompute_purchase_totals(db, db_parent.tp_id)
    await audit_crud.log_delete(
        db,
        page_name=page_name,
        record_id=f"{db_parent.tp_id} detail#{db_detail.tpd_id}",
        summary=summary,
        user_name=user_name,
        ip_address=ip_address,
        commit=False,
    )
    await db.commit()

    purchase = await get_purchase(db, db_parent.tp_id)
    assert purchase is not None
    return purchase


async def get_vendors_by_buyer(db: AsyncSession, buyer_id: int) -> List[VendorItem]:
    current_year = cambodia_now().year
    start_date = date(current_year, 1, 1)
    end_date = date(current_year, 12, 31)

    weight_subquery: Any = (
        select(
            text_to_int(TobaccoPurchase.vendor_id).label("vendor_id"),  # type: ignore[arg-type]
            func.sum(TobaccoPurchase.total_net_weight).label("total_weight")
        )
        .where(TobaccoPurchase.tp_date >= start_date)
        .where(TobaccoPurchase.tp_date <= end_date)
        .group_by(text_to_int(TobaccoPurchase.vendor_id))
    ).subquery()

    statement = (
        select(
            MemberFarmer,
            MfConYear.tobac_num,
            func.coalesce(weight_subquery.c.total_weight, 0.0)
        )
        .join(Represent, col(MemberFarmer.represent) == col(Represent.represent_id))
        .join(MfConYear, col(MfConYear.mf_id) == col(MemberFarmer.mf_id))
        .outerjoin(weight_subquery, col(MemberFarmer.mf_id) == weight_subquery.c.vendor_id)
        .where(Represent.p_id == buyer_id)
        .where(Represent.do_not_show == 0)
        .where(MemberFarmer.active == "YES")
        .where(MfConYear.year == current_year)
        .order_by(col(MemberFarmer.mf_id), col(MfConYear.mf_con_id))
    )
    result = await db.execute(statement)
    rows = result.all()
    return [
        VendorItem(
            mf_id=r[0].mf_id,
            name=r[0].name,
            mf_code=r[0].mf_code,
            address=r[0].address,
            tobac_num=r[1],
            purchased_weight=r[2],
            buyer_id=buyer_id,
        )
        for r in rows
    ]


async def search_vendors(db: AsyncSession, search: str = "", limit: int = 20) -> List[VendorItem]:
    current_year = cambodia_now().year

    statement = (
        select(MemberFarmer, Represent.p_id, MfConYear.tobac_num)
        .join(Represent, col(MemberFarmer.represent) == col(Represent.represent_id))
        .join(MfConYear, col(MfConYear.mf_id) == col(MemberFarmer.mf_id))
        .where(Represent.do_not_show == 0)
        .where(MemberFarmer.active == "YES")
        .where(col(Represent.p_id).is_not(None))
        .where(MfConYear.year == current_year)
    )
    search = search.strip()
    if search:
        pattern = f"%{search}%"
        statement = statement.where(
            col(MemberFarmer.name).ilike(pattern) | col(MemberFarmer.mf_code).ilike(pattern)
        )
    statement = statement.order_by(col(MemberFarmer.name)).limit(limit)
    result = await db.execute(statement)
    rows = result.all()
    return [
        VendorItem(
            mf_id=r[0].mf_id,
            name=r[0].name,
            mf_code=r[0].mf_code,
            address=r[0].address,
            tobac_num=r[2],
            buyer_id=r[1],
        )
        for r in rows
    ]


async def get_purchasers(db: AsyncSession) -> List[Purchaser]:
    result = await db.execute(
        select(Purchaser)
        .join(Represent, col(Purchaser.p_id) == col(Represent.p_id))
        .where(Represent.do_not_show == 0)
        .order_by(col(Represent.represent_id))
    )
    return list(result.scalars().all())


async def get_regions(db: AsyncSession) -> List[Region]:
    # Region.do_not_show is not maintained (always 0 for every row, including
    # legacy/unrelated entries like country names), so "active" regions are
    # derived the same way as active purchasers: via the Represent flag.
    result = await db.execute(
        select(Region)
        .join(Purchaser, col(Region.reg_id) == col(Purchaser.region))
        .join(Represent, col(Purchaser.p_id) == col(Represent.p_id))
        .where(Represent.do_not_show == 0)
        .distinct()
        .order_by(col(Region.reg_id))
    )
    return list(result.scalars().all())


async def get_ovens(db: AsyncSession) -> List[Oven]:
    result = await db.execute(select(Oven).where(Oven.do_not_show == 0).order_by(col(Oven.id)))
    return list(result.scalars().all())


async def get_tobacco_types(db: AsyncSession) -> List[Tobacco]:
    result = await db.execute(select(Tobacco).where(Tobacco.t_cate == 2, Tobacco.discontinue == 0).order_by(col(Tobacco.t_id)))
    return list(result.scalars().all())


def _purchase_to_report_rows(p: TobaccoPurchase, tobacco_map: dict[int, str]) -> list[dict[str, Any]]:
    """One row per detail line — Farmer ID/Inv No/Remark repeat, Grade/Qty/Price/Total are per-line."""
    farmer_id = p.vendor.mf_code if p.vendor else (p.vendor_id or "")
    details = sorted(p.details, key=lambda d: d.tpd_id or 0)
    return [
        {
            "farmer_id": farmer_id,
            "invoice_num": p.invoice_num,
            "grade": tobacco_map.get(d.tobacco_name, str(d.tobacco_name)),
            "gross_weight": d.gross_weight,
            "qty_kg": d.qty,
            "unit_price": d.price,
            "total_amount": d.total_amount,
            "remark": p.tp_note,
        }
        for d in details
    ]


async def get_purchase_report_data(
    db: AsyncSession,
    buyer_id: int,
    date_from: Optional[date] = None,
    date_to: Optional[date] = None,
    max_purchases: Optional[int] = None,
) -> dict[str, Any]:
    """Assemble header info + one row per purchase for the buyer's settlement report, within [date_from, date_to].

    max_purchases caps the query itself (fetching max_purchases + 1) so an
    unbounded date range can't pull the buyer's entire purchase history into
    memory before the caller's own row-count limit gets a chance to reject it.
    """
    date_to = date_to or cambodia_now().date()

    purchaser = await db.get(Purchaser, buyer_id)

    conditions = [TobaccoPurchase.buyer == buyer_id, TobaccoPurchase.tp_date <= date_to]
    if date_from:
        conditions.append(TobaccoPurchase.tp_date >= date_from)

    query = (
        select(TobaccoPurchase)
        .options(selectinload(TobaccoPurchase.details))  # type: ignore[arg-type]
        .options(selectinload(TobaccoPurchase.vendor))  # type: ignore[arg-type]
        .where(*conditions)
        .order_by(col(TobaccoPurchase.tp_date), col(TobaccoPurchase.tp_id))
    )
    if max_purchases is not None:
        query = query.limit(max_purchases + 1)

    result = await db.execute(query)
    purchases = result.scalars().all()

    tobacco_map = {t.t_id: (t.t_name_kh or t.t_name) for t in await get_tobacco_types(db) if t.t_id is not None}
    rows = [row for p in purchases for row in _purchase_to_report_rows(p, tobacco_map)]

    oven_ids = list({p.oven for p in purchases if p.oven})
    ovens: list[Oven] = []
    if oven_ids:
        oven_result = await db.execute(select(Oven).where(col(Oven.id).in_(oven_ids)))
        ovens = list(oven_result.scalars().all())
    region = await db.get(Region, purchaser.region) if purchaser and purchaser.region else None

    return {
        "representative": (purchaser.p_name_kh or purchaser.p_name) if purchaser else None,
        "region": (region.reg_name_kh or region.reg_name) if region else None,
        "oven": ", ".join(o.name_kh or o.name_en for o in ovens) or None,
        "report_date": cambodia_now().date(),
        "rows": rows,
    }
